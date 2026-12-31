import hashlib
import json
import lzma
import pickle
from datetime import datetime
from itertools import combinations
from uuid import uuid4

import cv2
import numpy as np

from arknights_mower import __version__
from arknights_mower.data import (
    agent_profession,
    agent_with_tags,
    recruit_agent,
)
from arknights_mower.models import noto_sans, riic_base_digits
from arknights_mower.utils import config, recruitment_manual
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.email import recruit_rarity, recruit_template, send_message
from arknights_mower.utils.graph import SceneGraphSolver
from arknights_mower.utils.image import cmatch, cropimg, loadres, thres2
from arknights_mower.utils.log import log_parent_context, logger
from arknights_mower.utils.mastery_recommendation import (
    get_cultivate_characters,
    get_cultivate_snapshot,
)
from arknights_mower.utils.recognize import Recognizer, Scene
from arknights_mower.utils.recruitment_record import RecruitmentRecorder
from arknights_mower.utils.recruitment_refresh_reader import (
    read_recruit_slot_remaining,
)
from arknights_mower.utils.resource_pkg import (
    register_resource_reload,
    resource_pkg_path,
)
from arknights_mower.utils.vector import va

number = riic_base_digits


def _load_recruit_models():
    with lzma.open(
        str(resource_pkg_path("arknights_mower/models/recruit_result.pkl")), "rb"
    ) as f:
        result = pickle.load(f)
    with lzma.open(
        str(resource_pkg_path("arknights_mower/models/recruit.pkl")), "rb"
    ) as f:
        tags = pickle.load(f)
    if not isinstance(result, dict) or not isinstance(tags, dict):
        raise ValueError("公开招募识别模型格式错误")
    return result, tags


recruit_res_template, tag_template = _load_recruit_models()


@register_resource_reload
def reload_resource_models() -> None:
    result, tags = _load_recruit_models()
    recruit_res_template.clear()
    recruit_res_template.update(result)
    tag_template.clear()
    tag_template.update(tags)


job_list = [
    "recruit/riic_res/CASTER",
    "recruit/riic_res/MEDIC",
    "recruit/riic_res/PIONEER",
    "recruit/riic_res/SPECIAL",
    "recruit/riic_res/SNIPER",
    "recruit/riic_res/SUPPORT",
    "recruit/riic_res/TANK",
    "recruit/riic_res/WARRIOR",
]
result_professions = {resource.rsplit("/", 1)[1] for resource in job_list}


def _unowned_recruit_names() -> set[str]:
    owned = get_cultivate_characters() if config.conf.mail_enable else None
    if not owned:
        return set()
    return {
        agent["name"]
        for char_id, agent in recruit_agent.items()
        if char_id not in owned
    }


def _match_tag(image):
    """标签须唯一胜出，且在相同位置比空白按钮更匹配。"""
    best = 0.0
    winner = None
    for name, template in tag_template.items():
        scores = cv2.matchTemplate(image, template, cv2.TM_CCORR_NORMED)
        _, score, _, pos = cv2.minMaxLoc(scores)
        if score > best:
            best, winner = score, (name, template, pos)
        elif score == best:
            winner = None
    if winner is None or not np.isfinite(best):
        return None

    # 归一化相关匹配会给空白底色正分。用相同范围的纯色模板排除这类匹配。
    name, template, (left, top) = winner
    h, w = template.shape[:2]
    region = image[top : top + h, left : left + w]
    blank = cv2.matchTemplate(region, np.ones_like(template), cv2.TM_CCORR_NORMED)[0, 0]
    if not best > blank:
        return None
    return name, best


class RecruitSolver(SceneGraphSolver):
    _manual_only = False
    _awaiting_recruit_main = False

    def __init__(self, device: Device = None, recog: Recognizer = None) -> None:
        super().__init__(device, recog)
        self.find_scope = {
            "recruit/begin_recruit": [(340, 200), (590, 300)],
            "recruit/job_requirements": [(100, 20), (300, 100)],
            "recruit/recruit_done": [(300, 250), (600, 340)],
            "recruit/recruit_lock": [(400, 120), (540, 220)],
        }

        # 四个招募栏位的位置 固定1920*1080所以直接写死了
        up = 270
        down = 1060
        left = 25
        right = 1890

        self.segments = {
            1: [(left, up), (950, 650)],
            2: [(970, up), (right, 650)],
            3: [(left, 690), (950, 650)],
            4: [(970, 690), (right, down)],
        }
        self.agent_choose = {}
        self.recruit_index = 1
        self._slot_log_parent = None
        # 默认要支援机械
        self.recruit_order_index = 2
        self.recruit_order = [6, 5, 1, 4, 3, 2]
        self.refresh = False
        self.result_agent = {}
        self.tags = {}
        self.ticket_number = None
        self._tag_observations = None
        self._refresh_requested_slot = None
        self._tag_group_ids = {}
        self._manual_entries = {}
        self._manual_start_requested = set()
        resource_version = None
        try:
            version_info = json.loads(
                resource_pkg_path("arknights_mower/data/version.json").read_text(
                    "utf-8"
                )
            )
            if isinstance(version_info, dict) and isinstance(
                version_info.get("res_version"), str
            ):
                resource_version = version_info["res_version"]
        except (OSError, ValueError):
            logger.warning("公招记录未能读取资源版本")
        self._recorder = RecruitmentRecorder(
            app_version=__version__,
            resource_version=resource_version,
            data_fingerprint=hashlib.sha256(
                json.dumps(recruit_agent, ensure_ascii=False, sort_keys=True).encode(
                    "utf-8"
                )
            ).hexdigest(),
        )

        self.normal = loadres("recruit/choose_template/normal")
        self.rare = loadres("recruit/choose_template/rare")

    def _prepare_actions(self):
        from arknights_mower.solvers.recruit_actions import run_actions

        self._action_slots = run_actions(self)
        # 定向操作留下的标签页、确认框或结果页仍属于原公招位。
        if self._action_slots and self.scene() != Scene.RECRUIT_MAIN:
            logger.warning("公招位操作后未回到公招主界面，结束本轮公招")
            return False
        self.recruit_index = 1
        self._load_manual_entries()
        return True

    def run_actions(self):
        """只处理明确提交的操作和手动选择。撤回后不启动普通公招。"""
        if not self._prepare_actions():
            return
        queued = {
            slot
            for slot, entry in self._manual_entries.items()
            if entry["status"] == "queued" and slot not in self._action_slots
        }
        if not queued:
            return
        self._action_slots = set(self.segments) - queued
        self.scene_graph_navigation(Scene.RECRUIT_MAIN)
        if self.scene() == Scene.RECRUIT_MAIN:
            self._manual_only = True
            try:
                self._run_slots()
            finally:
                self._manual_only = False

    def _run_slots(self):
        self._awaiting_recruit_main = True
        unfinished = "failed"
        try:
            super().run()
        except MowerExit:
            unfinished = "stopped"
            raise
        finally:
            for slot in tuple(self._manual_started_set()):
                self._release_manual_start(slot)
            self._finish_slot_log(unfinished)

    def run(self):
        self.add_recruit_param()
        if self._prepare_actions():
            self._run_slots()
        logger.debug("本轮公招领取结果：%s", self.result_agent)
        recruit_results = {}
        if self.agent_choose:
            for pos in self.agent_choose:
                if self.agent_choose[pos]["choosed"] is False:
                    continue
                if self.agent_choose[pos]["result"]:
                    recruit_results[pos] = self.agent_choose[pos]
        logger.debug("本轮公招已确认安排：%s", recruit_results)
        if self.agent_choose or self.result_agent:
            send_message(
                recruit_template.render(
                    recruit_results=recruit_results,
                    recruit_get_agent=self.result_agent,
                    unowned_names=_unowned_recruit_names(),
                    permit_count=self.ticket_number,
                    title_text="公招汇总",
                ),
                "公招汇总通知",
                "INFO",
                body_is_html=True,
            )
        return recruit_results, self.result_agent

    def _confirm_recruitment(self):
        choice = self.agent_choose[self.recruit_index]
        if choice["choosed"]:
            return
        choice["choosed"] = True
        tags = (
            "选择标签：" + "、".join(choice["tags"]) if choice["tags"] else "不选标签"
        )
        duration = (
            "1小时"
            if choice.get("minutes") == 60
            else "3小时50分"
            if choice["level"] == 1
            else "9小时"
        )
        extra = (
            {
                "log_recruitment": {
                    "event": "start",
                    "tags": list(choice["tags"]),
                    "rarity": choice["level"],
                }
            }
            if choice["tags"]
            else {}
        )
        logger.info(
            f"{self.recruit_index}号招募位：开始招募，{tags}，时长：{duration}",
            extra=extra,
        )

    def _record(self, method, *args, **kwargs):
        recorder = getattr(self, "_recorder", None)
        if recorder is not None:
            return getattr(recorder, method)(*args, **kwargs)

    def _observe_recruiting_slot(self):
        slot = self.recruit_index
        frame = getattr(self.recog, "_img", None)
        captured_at = getattr(self.recog, "capture_started_at", None)
        try:
            remaining = read_recruit_slot_remaining(frame, self.segments[slot][0])
        except MowerExit:
            raise
        except Exception:
            remaining = None
        if remaining is None:
            logger.warning("%s号招募位：剩余时间识别失败，继续公招", slot)
            self._record("observe_slot", slot, "recruiting")
            return None

        self._record(
            "observe_slot",
            slot,
            "recruiting",
            remaining_seconds=remaining,
            countdown_observed_at=captured_at.timestamp()
            if isinstance(captured_at, datetime)
            else None,
        )
        return remaining

    def _record_start_if_visible(self):
        try:
            scope = [
                va(self.segments[self.recruit_index][0], point)
                for point in self.find_scope["recruit/job_requirements"]
            ]
            recruiting = self.find("recruit/job_requirements", scope=scope)
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception:
            self._record(
                "recognition_failed",
                self.recruit_index,
                "start_confirmation",
                "slot_not_recognized",
            )
            return False
        if recruiting:
            self._observe_recruiting_slot()
            return True
        return False

    def _observe_start_result(self, action=None):
        if not self.wait_for_scene_stable(Scene.RECRUIT_MAIN):
            logger.debug(
                "公招开始后尚未回到主界面，保留当前招募位 %s", self.recruit_index
            )
            return False
        confirmed = self._record_start_if_visible()
        if not confirmed and self.scene() == Scene.RECRUIT_MAIN:
            for _ in range(3):
                self.sleep(0.4)
                if (
                    self.scene() == Scene.RECRUIT_MAIN
                    and self._record_start_if_visible()
                ):
                    confirmed = True
                    break
        if confirmed:
            self._manual_applied(self.recruit_index)
            self._confirm_recruitment()
            self.ticket_number -= 1
        if confirmed or not action:
            self._awaiting_recruit_main = True
            self.recruit_index += 1
        return True

    def _observe_refresh_stock(self):
        """顺路读取公招主界面的刷新次数，不改变公招操作。"""
        try:
            from arknights_mower.utils.recruitment_refresh import (
                save_refresh_observation,
            )
            from arknights_mower.utils.recruitment_refresh_reader import (
                read_recruit_refresh,
            )

            observation = read_recruit_refresh(self)
            if observation is not None:
                save_refresh_observation(**observation)
                return observation
        except (MowerExit, DeviceRecoveryError):
            raise
        except Exception as exc:
            logger.warning("公招刷新次数记录失败，继续原有公招：%s", exc)

    def _load_manual_entries(self):
        """缓存当前账号绑定的手动选择；读取失败只告警，不影响原有流程。"""
        self._manual_entries = {}
        self._manual_start_requested = set()
        self._tag_group_ids = {}
        try:
            entries = recruitment_manual.list_active()
        except Exception as exc:
            logger.warning("公招手动选择读取失败，按原有策略继续：%s", exc)
            return
        for entry in entries:
            self._manual_entries.setdefault(entry["slot"], entry)
        if self._manual_entries:
            logger.info(
                "公招手动选择待处理：%s",
                {slot: entry["status"] for slot, entry in self._manual_entries.items()},
            )

    def _manual_entries_map(self):
        entries = getattr(self, "_manual_entries", None)
        if entries is None:
            entries = {}
            self._manual_entries = entries
        return entries

    def _manual_started_set(self):
        started = getattr(self, "_manual_start_requested", None)
        if started is None:
            started = set()
            self._manual_start_requested = started
        return started

    def _manual_call(self, method, *args, **kwargs):
        """执行手动选择状态更新；任何失败都不能改变游戏操作。"""
        try:
            return getattr(recruitment_manual, method)(*args, **kwargs)
        except Exception as exc:
            logger.warning("公招手动选择状态更新失败，游戏操作继续：%s", exc)
            return None

    def _read_queued_entry(self, slot):
        """重新读取该位待执行选择；返回 (记录, 是否读取成功)。"""
        try:
            return recruitment_manual.get_queued_for_slot(slot), True
        except Exception as exc:
            logger.warning("公招手动选择读取失败，按原有策略继续：%s", exc)
            return None, False

    def _forget_manual_choice(self, slot):
        """丢弃该位的内存手动选择与已预置的自动选择。"""
        self._manual_entries_map().pop(slot, None)
        self._manual_started_set().discard(slot)
        choice = self.agent_choose.get(slot)
        if choice is not None and choice.get("manual_entry_id") is not None:
            del self.agent_choose[slot]

    def _manual_choice_valid_for_start(self, slot):
        """开始招募前，确认用户提交的标签仍在等待执行，且与本次选择一致。"""
        choice = self.agent_choose.get(slot) or {}
        if choice.get("manual_entry_id") is None:
            return True
        latest, _ = self._read_queued_entry(slot)
        if latest is None:
            logger.warning("%s 号位的手动选择已取消或暂不可用，本次跳过", slot)
            self._forget_manual_choice(slot)
            return False
        self._manual_entries_map()[slot] = latest
        latest_selected = list(latest.get("selected_tags") or ())
        if (
            latest["id"] != choice["manual_entry_id"]
            or latest["duration_minutes"] != choice["minutes"]
            or set(latest_selected) != set(choice["tags"])
        ):
            logger.warning("%s 号位的手动选择已更改，本次跳过", slot)
            self._forget_manual_choice(slot)
            return False
        return True

    def _manual_stale(self, entry, detail):
        slot = entry["slot"]
        self._manual_entries_map().pop(slot, None)
        choice = self.agent_choose.get(slot)
        if choice and choice.get("manual_entry_id") == entry["id"]:
            del self.agent_choose[slot]
        self._manual_call("mark_stale", entry["id"], detail)
        logger.info("公招位 %s 手动选择失效：%s", slot, detail)

    def _mark_manual_slot_state(self, slot, state):
        """按当前观察到的栏位状态结束无法再执行的手动选择。"""
        started = self._manual_started_set()
        if state == "recruiting" and slot in started:
            started.discard(slot)
            self._manual_applied(slot)
            return
        started.discard(slot)
        entry = self._manual_entries_map().get(slot)
        if entry is not None:
            self._manual_stale(entry, "slot_state_changed")

    def _apply_manual_choice(self, tags):
        """观察到 tag 后按用户已提交的组合预置 agent_choose。"""
        slot = self.recruit_index
        entry = self._manual_entries_map().get(slot)
        if entry is None:
            return
        if entry.get("status") != "queued":
            if set(tags) != set(entry.get("tags") or ()):
                self._manual_stale(entry, "tag_group_changed")
            return
        # 用户可能在运行中取消或改选，执行前必须重新读取存储。
        latest, _ = self._read_queued_entry(slot)
        if latest is None:
            self._forget_manual_choice(slot)
            logger.info("公招位 %s 手动选择已取消或暂不可用，按原有策略继续", slot)
            return
        entry = latest
        self._manual_entries_map()[slot] = entry
        if set(tags) != set(entry.get("tags") or ()):
            self._manual_stale(entry, "tag_group_changed")
            return
        selected = [tag for tag in (entry.get("selected_tags") or ()) if tag in tags]
        if not selected:
            return
        # 双稀有 tag 可能没有独立组合，按可计算的最高保底组合执行。
        try:
            combination, minutes = recruitment_manual.selected_combination(
                entry["combinations"], selected, entry["duration_minutes"]
            )
        except ValueError:
            logger.warning("公招位 %s 手动选择的组合已失效，按原有策略继续", slot)
            return
        candidates = [
            {
                "id": item["char_id"],
                "name": item["name"],
                "star": item["stars"],
            }
            for item in combination.get("candidates") or ()
            if isinstance(item.get("char_id"), str)
            and item["char_id"]
            and isinstance(item.get("name"), str)
            and item["name"]
        ]
        if not candidates:
            logger.warning("公招位 %s 手动选择缺少候选干员，按原有策略继续", slot)
            return
        self.agent_choose[slot] = {
            "tags": list(selected),
            "result": candidates,
            "level": combination["stars"],
            "choosed": False,
            "manual_entry_id": entry["id"],
            "minutes": minutes,
        }
        logger.info("%s 号位准备使用手动选择的标签 %s", slot, selected)

    def _release_manual_start(self, slot):
        if slot not in self._manual_started_set():
            return
        self._manual_started_set().discard(slot)
        choice = self.agent_choose.get(slot)
        if choice and not choice.get("action"):
            self._manual_call("release_start", choice["manual_entry_id"])

    def _manual_applied(self, slot):
        choice = self.agent_choose.get(slot) or {}
        entry_id = choice.get("manual_entry_id")
        if entry_id is None:
            return
        self._manual_started_set().discard(slot)
        self._manual_entries_map().pop(slot, None)
        if self._manual_call("mark_applied", entry_id) is None and not choice.get(
            "action"
        ):
            self._manual_call("release_start", entry_id)
        logger.info("%s 号位已按所选标签开始招募", slot)

    def _manual_no_permit(self, slot):
        choice = self.agent_choose.get(slot) or {}
        entry_id = choice.get("manual_entry_id")
        if entry_id is None:
            # 从主界面直接跳过该位时还没有预置选择，改用缓存的待执行记录。
            entry = self._manual_entries_map().get(slot)
            if entry is None or entry.get("status") != "queued":
                return
            entry_id = entry["id"]
        self._manual_call("set_status_detail", entry_id, "no_permit")
        logger.info("公招位 %s 暂无招募许可，手动选择继续等待执行", slot)

    def _save_manual_pending(self, reason, tags, tem_res, recruit_cal_result, level):
        """记录稀有 tag 的手动选择；返回新建/复用/保存失败三种结果。"""
        tag_group_id = getattr(self, "_tag_group_ids", {}).get(self.recruit_index)
        if not tag_group_id:
            logger.warning(
                "公招位 %s 缺少 tag 组编号，未保存手动选择", self.recruit_index
            )
            return None

        def combinations_of(entries):
            return [
                {
                    "tags": list(combination["tag"]),
                    "stars": stars,
                    "candidates": [
                        {
                            "char_id": agent["id"],
                            "name": agent["name"],
                            "stars": agent["star"],
                        }
                        for agent in combination["result"]
                    ][:24],
                }
                for stars, entries_at_star in entries
                for combination in entries_at_star
            ][:25]

        combinations = combinations_of(tem_res.items())
        recommended = combinations_of([(level, [recruit_cal_result[-1]])])[0]
        try:
            _, created = recruitment_manual.save_pending(
                self.recruit_index,
                tag_group_id,
                reason,
                list(tags),
                combinations,
                recommended=recommended,
                expected_star=level,
            )
        except Exception as exc:
            logger.warning("公招手动选择保存失败，游戏操作继续：%s", exc)
            return None
        logger.info(
            "公招位 %s 稀有 tag 已记录，等待用户在公招统计页面选择（%s）",
            self.recruit_index,
            reason,
        )
        return created

    def transition(self) -> bool:
        slot = self.recruit_index
        parent = getattr(self, "_slot_log_parent", None)
        if parent is not None and parent["slot"] != slot:
            self._finish_slot_log("stopped")
            parent = None
        with log_parent_context(parent):
            finished = self._transition()
        if self.recruit_index != slot or finished:
            self._release_manual_start(slot)
        # 主界面可能先跳过未提交的招募位，再为目标位开启检查。
        active = getattr(self, "_slot_log_parent", None)
        if active is not None and active["slot"] != self.recruit_index:
            self._finish_slot_log("completed")
        return finished

    def _begin_slot_log(self, action):
        parent = getattr(self, "_slot_log_parent", None)
        if parent is None:
            parent = self._slot_log_parent = {
                "type": "recruitment-slot",
                "id": uuid4().hex,
                "slot": self.recruit_index,
            }
            logger.info(
                "%s号招募位：%s",
                self.recruit_index,
                action,
                extra={
                    "log_event": {**parent, "phase": "started"},
                    "log_parent": parent,
                },
            )
        return parent

    def _finish_slot_log(self, phase):
        parent = getattr(self, "_slot_log_parent", None)
        if parent is None:
            return
        self._slot_log_parent = None
        message = {
            "completed": "检查完成",
            "failed": "检查未完成",
            "stopped": "已停止检查",
        }[phase]
        logger.info(
            "%s号招募位：%s",
            parent["slot"],
            message,
            extra={"log_event": {**parent, "phase": phase}, "log_parent": parent},
        )

    def _skip_tag_page(self):
        # 返回键可能未生效。重新看到主界面前，当前画面仍属于上一位。
        self._awaiting_recruit_main = True
        self.recruit_index += 1
        self.back()

    def _transition(self) -> bool:
        if (scene := self.scene()) == Scene.RECRUIT_MAIN:
            self._awaiting_recruit_main = True
            self._observe_refresh_stock()
            while self.recruit_index in getattr(self, "_action_slots", ()):
                self.recruit_index += 1
            if self.recruit_index > 4:
                logger.info("结束公招")
                return True
            if (
                self._manual_only
                and self.recruit_index not in self._manual_started_set()
            ):
                latest, _ = self._read_queued_entry(self.recruit_index)
                if (
                    not latest
                    or latest["id"] != self._manual_entries[self.recruit_index]["id"]
                ):
                    self.recruit_index += 1
                    return
            job_requirements_scope = [
                va(
                    self.segments[self.recruit_index][0],
                    self.find_scope["recruit/job_requirements"][0],
                ),
                va(
                    self.segments[self.recruit_index][0],
                    self.find_scope["recruit/job_requirements"][1],
                ),
            ]
            begin_recruit_scope = [
                va(
                    self.segments[self.recruit_index][0],
                    self.find_scope["recruit/begin_recruit"][0],
                ),
                va(
                    self.segments[self.recruit_index][0],
                    self.find_scope["recruit/begin_recruit"][1],
                ),
            ]
            recruit_done_scope = [
                va(
                    self.segments[self.recruit_index][0],
                    self.find_scope["recruit/recruit_done"][0],
                ),
                va(
                    self.segments[self.recruit_index][0],
                    self.find_scope["recruit/recruit_done"][1],
                ),
            ]
            recruit_lock_scope = [
                va(
                    self.segments[self.recruit_index][0],
                    self.find_scope["recruit/recruit_lock"][0],
                ),
                va(
                    self.segments[self.recruit_index][0],
                    self.find_scope["recruit/recruit_lock"][1],
                ),
            ]

            if self.find("recruit/job_requirements", scope=job_requirements_scope):
                self._observe_recruiting_slot()
                self._mark_manual_slot_state(self.recruit_index, "recruiting")
                if self.recruit_index in self.agent_choose.keys():
                    self._confirm_recruitment()
                logger.debug("%s号招募位：正在招募", self.recruit_index)
                self.recruit_index = self.recruit_index + 1
                return
            elif self.recruit_index in self._manual_started_set():
                # 已发出开始指令，主界面尚未确认。本轮不再进入该位。
                self.recruit_index += 1
                return
            elif pos := self.find("recruit/recruit_lock", scope=recruit_lock_scope):
                self._record("observe_slot", self.recruit_index, "locked")
                self._mark_manual_slot_state(self.recruit_index, "locked")
                logger.debug("%s号招募位：尚未解锁", self.recruit_index)
                self._finish_slot_log("completed")
                if self._manual_only:
                    self.recruit_index += 1
                    return
                return True
            elif pos := self.find("recruit/recruit_done", scope=recruit_done_scope):
                self._record("observe_slot", self.recruit_index, "completed")
                self._mark_manual_slot_state(self.recruit_index, "completed")
                if self._manual_only:
                    self.recruit_index += 1
                    return
                self._record("request_collection", self.recruit_index)
                logger.debug("%s号招募位：招募完成，领取干员", self.recruit_index)
                with log_parent_context(self._begin_slot_log("准备领取干员")):
                    self._awaiting_recruit_main = False
                    self.tap(pos)
                return
            elif pos := self.find("recruit/begin_recruit", scope=begin_recruit_scope):
                self.ticket_number = self.get_ticket_number()
                self._record(
                    "observe_slot",
                    self.recruit_index,
                    "available",
                    permit_count=self.ticket_number,
                )
                if self.ticket_number == 0:
                    self._record("record_decision", self.recruit_index, "no_permit")
                    self._manual_no_permit(self.recruit_index)
                    logger.debug(
                        "%s号招募位：招募券0张，跳过空闲栏位", self.recruit_index
                    )
                    self.recruit_index = self.recruit_index + 1
                    return
                with log_parent_context(self._begin_slot_log("检查招募标签")):
                    self._awaiting_recruit_main = False
                    self.tap(pos)
                    if not self.wait_for_scene_stable(Scene.RECRUIT_TAGS):
                        logger.debug(
                            f"[begin recruit] scene not stable, keep index={self.recruit_index}"
                        )
                return
            else:
                self.sleep()

        elif self._awaiting_recruit_main and scene in (
            Scene.RECRUIT_TAGS,
            Scene.REFRESH_TAGS,
        ):
            # 遗留的标签无法归属到当前公招位，先退出再从主界面定位。
            self.back()
            if scene == Scene.REFRESH_TAGS and self.scene() == Scene.RECRUIT_TAGS:
                self.back()
            if not self.wait_for_scene_stable(Scene.RECRUIT_MAIN):
                logger.warning("未能从标签页返回公招主界面，结束本轮公招")
                return True
        elif self._awaiting_recruit_main and scene in (Scene.RECRUIT_AGENT, Scene.SKIP):
            logger.warning("无法确认收取结果所属的公招位，保留当前画面并结束本轮公招")
            return True
        elif scene == Scene.RECRUIT_TAGS:
            if self.recruit_index in self._manual_started_set():
                # 点击后仍看到标签页时只核对结果，不重复点击。
                if (
                    not self._observe_start_result()
                    and self.scene() == Scene.RECRUIT_TAGS
                ):
                    self._skip_tag_page()
                return
            self.ticket_number = self.get_ticket_number()

            if self.recruit_index not in self.tags.keys() or self.refresh:
                self._tag_observations = None
                tmp_tags = self.get_recruit_tag()
                if not tmp_tags or len(tmp_tags) != 5:
                    self._record(
                        "recognition_failed",
                        self.recruit_index,
                        "tags",
                        "tag_region_selected_or_unreadable",
                    )
                    logger.warning(
                        "%s号招募位：未能识别全部标签，本轮跳过", self.recruit_index
                    )
                    self._finish_slot_log("failed")
                    self._skip_tag_page()
                    return
                self.tags[self.recruit_index] = tmp_tags
                tag_group_id = self._record(
                    "observe_tags",
                    self.recruit_index,
                    self._tag_observations
                    if self._tag_observations is not None
                    else tmp_tags,
                    permit_count=self.ticket_number,
                )
                if tag_group_id:
                    self._tag_group_ids[self.recruit_index] = tag_group_id
                self.refresh = False
                logger.debug(
                    "%s号招募位：标签坐标：%s",
                    self.recruit_index,
                    self.tags[self.recruit_index],
                )
                logger.info(
                    f"{self.recruit_index}号招募位：识别标签："
                    + "、".join(self.tags[self.recruit_index]),
                    extra={
                        "log_recruitment": {
                            "event": "tags",
                            "tags": list(self.tags[self.recruit_index]),
                            "rarity": None,
                        }
                    },
                )

            choice = self.agent_choose.get(self.recruit_index, {})
            action = choice.get("action")
            if choice.get("manual_entry_id") is not None:
                if not self._manual_choice_valid_for_start(self.recruit_index):
                    self._skip_tag_page()
                    return
            elif not action:
                self._apply_manual_choice(self.tags[self.recruit_index])
            choice = self.agent_choose.get(self.recruit_index, {})
            manual = choice.get("manual_entry_id") is not None
            if self._manual_only and not manual:
                self._skip_tag_page()
                return

            if choice:
                # 手动选择的三星组合不能被自动刷新掉。
                if choice["level"] == 3 and not action and not manual:
                    if pos := self.find("recruit/refresh"):
                        self._record("request_refresh", self.recruit_index)
                        self._refresh_requested_slot = self.recruit_index
                        self.tap(pos)
                        del self.tags[self.recruit_index]
                        del self.agent_choose[self.recruit_index]
                        self.refresh = True
                        return

                choose = self.agent_choose[self.recruit_index]["tags"]
                tags = self.tags[self.recruit_index]
                logger.debug("%s号招募位：待选标签：%s", self.recruit_index, choose)
                tag_all_choose = True
                for x in choose:
                    h, w, _ = tag_template[x].shape
                    tag_img = cropimg(self.recog.img, [tags[x], va(tags[x], (w, h))])

                    if self.tag_not_choosed(tag_img):
                        tag_all_choose = False
                        self.tap(tags[x])

                if tag_all_choose is False:
                    return

                if self.ticket_number == 0:
                    self._record("record_decision", self.recruit_index, "no_permit")
                    self._manual_no_permit(self.recruit_index)
                    self._skip_tag_page()
                    return

                recruit_result_level = choice["level"]
                recruit_time_choose = choice.get(
                    "minutes", 230 if recruit_result_level == 1 else 540
                )

                if (
                    self.ticket_number < config.conf.recruitment_permit
                    and not action
                    and not manual
                    and recruit_result_level == 3
                ):
                    self._record(
                        "record_decision", self.recruit_index, "permit_reserved"
                    )
                    logger.info(
                        f"{self.recruit_index}号招募位：招募券{self.ticket_number}张，"
                        f"低于三星招募阈值{config.conf.recruitment_permit}张，本次跳过"
                    )
                    self._skip_tag_page()
                    return

                recruit_time = divmod(recruit_time_choose, 60)

                now_time = [
                    self.get_recruit_time("hour"),
                    self.get_recruit_time("minute"),
                ]

                if recruit_time[1] and now_time[0] != recruit_time[0]:
                    self.choose_time(now_time[0], recruit_time[0], mode="hour")
                    return

                if now_time[1] != recruit_time[1]:
                    self.choose_time(now_time[1], recruit_time[1], mode="minute")
                    return

                if now_time[0] != recruit_time[0]:
                    self.choose_time(now_time[0], recruit_time[0], mode="hour")
                    return

                if action:
                    from arknights_mower.utils.recruitment_actions import (
                        Conflict,
                        check_running,
                    )

                if action or manual:
                    for tag, pos in tags.items():
                        h, w, _ = tag_template[tag].shape
                        image = cropimg(self.recog.img, [pos, va(pos, (w, h))])
                        if self.tag_not_choosed(image) == (tag in choose):
                            if action:
                                raise Conflict("所选标签与画面不符，已停止招募")
                            logger.warning(
                                "%s 号位所选标签与画面不符，本次跳过",
                                self.recruit_index,
                            )
                            self._forget_manual_choice(self.recruit_index)
                            self._skip_tag_page()
                            return
                if action:
                    # 追加加急的手动选择已由操作队列认领。
                    check_running(action)
                elif manual and not self._manual_call(
                    "claim_start",
                    choice["manual_entry_id"],
                    self.recruit_index,
                    choose,
                    recruit_time_choose,
                ):
                    logger.warning(
                        "%s 号位手动选择已变化或暂不可用，本次跳过", self.recruit_index
                    )
                    self._forget_manual_choice(self.recruit_index)
                    self._skip_tag_page()
                    return
                if manual:
                    self._manual_started_set().add(self.recruit_index)
                self._record(
                    "request_start",
                    self.recruit_index,
                    selected_tags=list(choose),
                    duration_minutes=now_time[0] * 60 + now_time[1],
                    expected_star=recruit_result_level,
                    candidates=self.agent_choose[self.recruit_index]["result"],
                    permit_count=self.ticket_number,
                    automatic=not action and not manual,
                )
                if action:
                    action["attempted"] = True
                self.tap_element("recruit/start_recruit")
                self._observe_start_result(action)
                return
            else:
                self.recruit_tags(self.tags[self.recruit_index])
        elif self._manual_only and scene not in self.waiting_scene:
            return True
        elif scene == Scene.REFRESH_TAGS:
            self.tap_element("recruit/refresh_comfirm")
            self.sleep(1.0)
            # 等待返回 RECRUIT_MAIN 场景
            for _ in range(5):  # 最多尝试5次
                if (scene := self.scene()) == Scene.RECRUIT_TAGS:
                    self._record_refresh_return()
                    self.back()
                    self.sleep(1.0)
                elif scene == Scene.RECRUIT_MAIN:
                    self._record_refresh_return()
                    logger.debug(f"[refresh confirm] back to RECRUIT_MAIN: {scene}")
                    break
                elif scene in self.waiting_scene:
                    self.waiting_solver()
                    self.sleep(1.0)
                else:
                    self.sleep(1.0)
                logger.debug(f"[refresh confirm] scene before back: {scene}")
        elif scene == Scene.RECRUIT_AGENT:
            return self.recruit_result()
        elif scene == Scene.SKIP:
            self.tap_element("skip")
        elif scene in self.waiting_scene:
            self.waiting_solver()
        else:
            self.scene_graph_navigation(Scene.RECRUIT_MAIN)

    def _record_refresh_return(self):
        slot = getattr(self, "_refresh_requested_slot", None)
        if slot is not None:
            self._record("confirm_refresh", slot)
            self._refresh_requested_slot = None

    def recruit_result(self):
        if self.recruit_index in self.result_agent:
            self.tap((950, 150))
            return

        attempt = 1
        remaining_early_reads = 3
        result, retry_soon = self._read_result()
        for _ in range(4):
            if result is not None:
                break
            interval = 1
            if retry_soon and remaining_early_reads:
                # 半秒补读之间仍保留每秒一次的常规识别。
                self.sleep(0.5)
                result, _ = self._read_result()
                attempt += 1
                if result is not None:
                    break
                remaining_early_reads -= 1
                interval = 0.5
            self.sleep(interval)
            result, retry_soon = self._read_result()
            attempt += 1

        if result is None:
            logger.warning(
                "连续%s次未能确认公招干员的职业和姓名，结束本次公招",
                attempt,
                extra={"archive_screenshots": True},
            )
            self._record(
                "recognition_failed",
                self.recruit_index,
                "result",
                "result_not_recognized",
            )
            self._finish_slot_log("failed")
            self.recog.update()
            return True

        name, char_id, score = result
        operator = recruit_agent[char_id]
        self._record(
            "observe_result",
            self.recruit_index,
            char_id=char_id,
            name=name,
            stars=operator["stars"],
            score=score,
            operator_tags=operator.get("tags"),
        )
        self.result_agent[self.recruit_index] = name
        logger.info(
            f"{self.recruit_index}号招募位：招募获得：{name}",
            extra={"log_agents": [name]},
        )
        self.tap((500, 500))

    def _read_result(self) -> tuple[tuple[str, str, float] | None, bool]:
        icons = [
            (resource, pos) for resource in job_list if (pos := self.find(resource))
        ]
        if len(icons) != 1:
            return None, False
        resource, pos = icons[0]
        profession = resource.rsplit("/", 1)[1]
        img = cropimg(self.recog.gray, ((pos[1][0], 730), (1800, 860)))
        if not img.size:
            return None, False
        img = cv2.threshold(img, 220, 255, cv2.THRESH_BINARY)[1]
        columns = np.flatnonzero(img.any(axis=0))
        if not columns.size:
            return None, False
        # 前 500 列可容纳四个 120 像素的汉字及左侧间距。中间字被遮挡时保留后续笔画。
        # 仅当首段连续 100 列以上的空白隔开了远处的亮区时，才排除动画亮点和信物。
        gaps = np.flatnonzero(np.diff(columns) > 100)
        if gaps.size:
            right = columns[gaps[0] + 1]
            if right >= 500:
                img[:, right:] = 0

        # 只在已定位的图标框内复核。模糊图标仍可用于定位姓名，但不能排除其他职业。
        icon_score, _ = self.template_match(resource, pos)

        # 所有职业共用模板宽度，短姓名的评分仍包含右侧文字。
        width = max((res.shape[1] for res in recruit_res_template.values()), default=0)
        if width > img.shape[1]:
            return None, False
        candidates = {}
        for operator_id, res in recruit_res_template.items():
            name = recruit_agent.get(operator_id, {}).get("name")
            if not name or res.shape[0] > img.shape[0]:
                continue
            known = agent_profession.get(name)
            if (
                icon_score >= 0.9
                and known in result_professions
                and known != profession
            ):
                continue
            template = np.pad(res, ((0, 0), (0, width - res.shape[1])))
            result = cv2.matchTemplate(img, template, cv2.TM_CCORR_NORMED)
            score = cv2.minMaxLoc(result)[1]
            if name not in candidates or score > candidates[name][0]:
                candidates[name] = (score, operator_id)
        ranked = sorted(candidates, key=lambda name: candidates[name][0], reverse=True)
        if not ranked:
            return None, False
        logger.debug(
            "%s号招募位：开包姓名匹配，职业 %s 得分 %.3f，姓名候选 %s",
            self.recruit_index,
            profession,
            icon_score,
            [
                (candidate, round(candidates[candidate][0], 4))
                for candidate in ranked[:2]
            ],
        )
        name = ranked[0]
        score, operator_id = candidates[name]
        if len(ranked) > 1 and score - candidates[ranked[1]][0] < 0.03:
            return None, False
        winner_profession = agent_profession.get(name)
        if winner_profession in result_professions and winner_profession != profession:
            return None, False
        if score < 0.65:
            return None, score > 0.5
        return (name, operator_id, score), False

    def recruit_tags(self, tags):
        tem_res = self.recruit_cal(sorted(tags))
        robot_choice = None
        if (
            config.conf.recruit_auto_robot
            and "支援机械" in tags
            and tem_res[3]
            and not any(tem_res[level] for level in (4, 5, 6))
        ):
            robot_choice = self.unfinished_robot_choice(tem_res[1])
        recruit_cal_result = None
        recruit_result_level = -1

        if robot_choice is not None:
            recruit_result_level = 1
            recruit_cal_result = [robot_choice]
        else:
            for index in self.recruit_order:
                if tem_res[index]:
                    recruit_result_level = index
                    break
        if recruit_result_level == -1:
            logger.debug("筛选结果为 {}".format(tem_res))
            logger.error(f"{self.recruit_index}号招募位：标签筛选失败")
            raise ValueError("筛选tag失败")
        elif robot_choice is not None:
            logger.info("支援机械候选均未满潜，自动招募")
        elif recruit_result_level != 3 and self.all_same_res(
            tem_res, recruit_result_level
        ):
            recruit_cal_result = [tem_res[recruit_result_level][-1]]
        else:
            recruit_cal_result = tem_res[recruit_result_level]
        self._record(
            "record_decision",
            self.recruit_index,
            "calculated",
            expected_star=recruit_result_level,
            combinations=[
                {
                    "tags": list(combination["tag"]),
                    "stars": stars,
                    "char_ids": [item["id"] for item in combination["result"]],
                }
                for stars, combinations_at_star in tem_res.items()
                for combination in combinations_at_star
            ],
        )
        logger.debug(
            "%s号招募位：候选等级%s星，等价折叠后有%d组标签",
            self.recruit_index,
            recruit_result_level,
            len(recruit_cal_result),
        )

        if self.recruit_order.index(recruit_result_level) <= self.recruit_order_index:
            tag_combinations = []
            seen = set()
            for candidate in tem_res[recruit_result_level]:
                combination = tuple(candidate["tag"])
                if combination not in seen:
                    seen.add(combination)
                    tag_combinations.append(
                        {"tags": list(combination), "rarity": recruit_result_level}
                    )
            logger.info(
                f"{self.recruit_index}号招募位：发现稀有标签："
                + "；".join("＋".join(item["tags"]) for item in tag_combinations),
                extra={
                    "log_recruitment": {
                        "event": "rare",
                        "combinations": tag_combinations,
                        "rarity": recruit_result_level,
                    }
                },
            )
            manual_reason = None
            if recruit_result_level == 6 or (
                recruit_result_level == 1 and robot_choice is None
            ):
                manual_reason = "manual_rare_tag"
                logger.debug(
                    "%s号招募位：按当前设置保留%s星标签",
                    self.recruit_index,
                    recruit_result_level,
                )
            elif (
                recruit_result_level == 5
                and config.conf.recruit_auto_5 == 2
                and (not config.conf.recruit_auto_only5 or len(recruit_cal_result) > 1)
            ):
                manual_reason = "manual_five_star"
                logger.debug(
                    "%s号招募位：五星手动策略，唯一组合自动选择=%s，等价折叠后组合数=%d",
                    self.recruit_index,
                    config.conf.recruit_auto_only5,
                    len(recruit_cal_result),
                )
            notify = True
            if manual_reason is not None:
                created = self._save_manual_pending(
                    manual_reason,
                    tags,
                    tem_res,
                    recruit_cal_result,
                    recruit_result_level,
                )
                # 保存失败时保留原有通知；复用已有记录时不重复发送。
                notify = True if created is None else created
            if notify:
                send_message(
                    recruit_rarity.render(
                        recruit_results=recruit_cal_result,
                        unowned_names=_unowned_recruit_names(),
                        title_text="稀有tag通知",
                    ),
                    "公招出现稀有标签",
                    "WARNING",
                    body_is_html=True,
                )
            if manual_reason is not None:
                self._record(
                    "record_decision",
                    self.recruit_index,
                    manual_reason,
                    expected_star=recruit_result_level,
                )
                logger.info(f"{self.recruit_index}号招募位：保留标签，等待手动选择")
                self._skip_tag_page()
                return

        if recruit_result_level != 3:
            self.agent_choose[self.recruit_index] = {
                "tags": list(recruit_cal_result[-1]["tag"]),
                "result": list(recruit_cal_result[-1]["result"]),
                "level": recruit_result_level,
                "choosed": False,
            }
            return

        self.agent_choose[self.recruit_index] = {
            "tags": [],
            "result": [{"id": "", "name": "随机三星干员", "star": 3}],
            "level": recruit_result_level,
            "choosed": False,
        }

        return

    def unfinished_robot_choice(self, choices):
        snapshot = get_cultivate_snapshot()
        if not snapshot:
            return None
        characters = {char["id"]: char for char in snapshot["data"]["characters"]}
        items = snapshot["data"].get("items")
        if not isinstance(items, list) or any(
            not isinstance(item, dict)
            or not isinstance(item.get("id"), str)
            or not str(item.get("count", "")).isdigit()
            for item in items
        ):
            return None
        tokens = {item["id"]: int(item["count"]) for item in items}
        if len(tokens) != len(items):
            return None
        reserved = {}
        for choice in self.agent_choose.values():
            if choice["level"] == 1 and choice["choosed"]:
                for agent in choice["result"]:
                    reserved[agent["id"]] = reserved.get(agent["id"], 0) + 1
        unfinished = {
            char_id
            for char_id, char in characters.items()
            if type(char.get("potentialRank")) is int
            and 0 <= char["potentialRank"] < 5
            and char["potentialRank"]
            + tokens.get(f"p_{char_id}", 0)
            + reserved.get(char_id, 0)
            < 5
        }
        eligible = [
            choice
            for choice in choices
            if "支援机械" in choice["tag"]
            and choice["result"]
            and all(agent["id"] in unfinished for agent in choice["result"])
        ]
        return min(
            eligible,
            key=lambda choice: (len(choice["result"]), len(choice["tag"])),
            default=None,
        )

    def all_same_res(self, recruit_cal_res, index):
        tmp_list = recruit_cal_res[index]
        last_res = tmp_list[-1]
        for i in range(len(tmp_list) - 2, -1, -1):
            if tmp_list[i]["result"] != last_res["result"]:
                return False
        return True

    def recruit_cal(self, tags: list[str]):
        logger.debug("公招候选计算：输入标签：%s", tags)
        index_dict = {k: i for i, k in enumerate(self.recruit_order)}
        combined_agent = {}
        if "新手" in tags:
            tags.remove("新手")
        for item in combinations(tags, 1):
            tmp = agent_with_tags[item[0]]

            if len(tmp) == 0:
                continue
            tmp.sort(key=lambda k: k["star"], reverse=True)
            combined_agent[item] = tmp
        for item in combinations(tags, 2):
            tmp = [j for j in agent_with_tags[item[0]] if j in agent_with_tags[item[1]]]

            if len(tmp) == 0:
                continue
            tmp.sort(key=lambda k: k["star"])
            combined_agent[item] = tmp
        for item in combinations(tags, 3):
            tmp1 = [
                j for j in agent_with_tags[item[0]] if j in agent_with_tags[item[1]]
            ]
            tmp = [j for j in tmp1 if j in agent_with_tags[item[2]]]

            if len(tmp) == 0:
                continue
            tmp.sort(key=lambda k: k["star"], reverse=True)
            combined_agent[item] = tmp

        sorted_list = sorted(
            combined_agent.items(), key=lambda x: index_dict[x[1][0]["star"]]
        )

        result_dict = {}
        for item in sorted_list:
            result_dict[item[0]] = []
            max_star = -1
            min_star = 7
            for agent in item[1]:
                if "高级资深干员" not in item[0] and agent["star"] == 6:
                    continue
                if agent["star"] > max_star:
                    max_star = agent["star"]
                if agent["star"] < min_star:
                    min_star = agent["star"]
            for agent in item[1]:
                if max_star > 1 and agent["star"] == 2:
                    continue
                if max_star > 1 and agent["star"] == 1:
                    continue
                if max_star < 6 and agent["star"] == 6:
                    continue
                result_dict[item[0]].append(agent)

            try:
                for key in list(result_dict.keys()):
                    if len(result_dict[key]) == 0:
                        result_dict.pop(key)

                result_dict[item[0]] = sorted(
                    result_dict[item[0]], key=lambda x: x["star"], reverse=True
                )
                min_star = result_dict[item[0]][-1]["star"]
                for res in result_dict[item[0]][:]:
                    if res["star"] > min_star:
                        result_dict[item[0]].remove(res)
            except KeyError:
                logger.debug("Recruit Cal Key Error :{}".format(result_dict))
                continue
        result = {
            6: [],
            5: [],
            4: [],
            3: [],
            2: [],
            1: [],
        }
        for tag in result_dict:
            result[result_dict[tag][0]["star"]].append(
                {"tag": tag, "result": result_dict[tag]}
            )
        for item in result:
            if result[item]:
                logger.debug("公招%s星候选组合：%s", item, result[item])
        return result

    def get_recruit_tag(self) -> dict | bool:
        self._tag_observations = None
        up = 520
        down = 740
        left = 530
        right = 1300

        frame = self.recog.img
        if getattr(frame, "shape", None) != (1080, 1920, 3):
            return False
        img = frame[up:down, left:right]
        tags_img = self.split_tags(img)
        if len(tags_img) != 5:
            return False
        tags = {}
        observations = []
        h, w, _ = img.shape

        for index, value in enumerate(tags_img):
            if self.tag_not_choosed(value) is False:
                return False
            match = _match_tag(value)
            if match is None:
                return False
            name, score = match
            if name in tags:
                return False
            tag_pos = (
                int(left + (index % 3) * int(w / 3) + 30),
                int(up + int(index / 3) * int(h / 2) + 30),
            )
            tags[name] = tag_pos
            observations.append(
                {
                    "tag": name,
                    "x": tag_pos[0],
                    "y": tag_pos[1],
                    "score": score,
                }
            )
        self._tag_observations = observations
        return tags

    def split_tags(self, img):
        tag_img = []
        h, w, _ = img.shape
        ori_img = img
        tag_h, tag_w = int(h / 2), int(w / 3)
        for i in range(0, 2):
            for j in range(0, 3):
                if i * j == 2:
                    continue
                tag_img.append(img[0:tag_h, 0:tag_w])
                img = img[0:h, tag_w:w]
            img = ori_img[tag_h:h, 0:w]

        return tag_img

    def get_ticket_number(self, height: int | None = 0, thres: int | None = 180):
        p1, p2 = self.find("recruit/ticket")
        p3, _ = self.find("recruit/stone")
        p1 = (p2[0], p1[1] + 10)
        p3 = (p3[0] - 30, p2[1] - 5)
        img = cropimg(self.recog.gray, (p1, p3))
        default_height = 29
        if height and height != default_height:
            scale = default_height / height
            img = cv2.resize(img, None, None, scale, scale)
        img = thres2(img, thres)
        contours, _ = cv2.findContours(img, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        rect = [cv2.boundingRect(c) for c in contours]
        rect.sort(key=lambda c: c[0])
        value = 0
        for x, y, w, h in rect:
            digit = cropimg(img, ((x, y), (x + w, y + h)))
            digit = cv2.copyMakeBorder(
                digit, 10, 10, 10, 10, cv2.BORDER_CONSTANT, None, (0,)
            )
            if digit.size < 800:
                continue
            score = []
            for i in range(10):
                im = number[i]
                if digit.shape[0] < im.shape[0] or digit.shape[1] < im.shape[1]:
                    continue
                result = cv2.matchTemplate(digit, im, cv2.TM_SQDIFF_NORMED)
                min_val, _, _, _ = cv2.minMaxLoc(result)
                score.append((min_val, i))
            # 阈值化可能把一个数字分成两块；无法匹配模板的碎片不是一位数字。
            if not score:
                continue
            value = value * 10 + min(score)[1]
        return value

    def add_recruit_param(self):
        if not config.conf.recruit_robot:
            self.recruit_order = [6, 5, 4, 3, 2, 1]
            self.recruit_order_index = 1

    def tag_not_choosed(self, tag: np.ndarray):
        if cmatch(tag, self.normal, thresh=80) or cmatch(tag, self.rare, thresh=80):
            return False

        return True

    def get_recruit_time(
        self, mode="hour" or "minute", height: int | None = 84, thres: int | None = 100
    ):
        area = []
        if mode == "hour":
            area = [(610, 280), (750, 400)]
        elif mode == "minute":
            area = [(850, 280), (980, 400)]

        img = cropimg(self.recog.gray, area)
        templates = noto_sans
        default_height = 28

        if height and height != default_height:
            scale = default_height / height
            img = cv2.resize(img, None, None, scale, scale)
        img = thres2(img, thres)
        contours, _ = cv2.findContours(img, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        rect = [cv2.boundingRect(c) for c in contours]
        rect.sort(key=lambda c: c[0])

        value = 0
        img = cv2.bitwise_not(img)
        for x, y, w, h in rect:
            digit = cropimg(img, ((x, y), (x + w, y + h)))
            digit = cv2.copyMakeBorder(
                digit, 10, 10, 10, 10, cv2.BORDER_CONSTANT, None, (0,)
            )
            if digit.size < 900:
                continue
            score = []
            for i in range(10):
                im = templates[i]
                result = cv2.matchTemplate(digit, im, cv2.TM_SQDIFF_NORMED)
                min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
                score.append(min_val)
            value = value * 10 + score.index(min(score))

        return value

    def choose_time(self, now_time: int, to_time: int, mode="hour"):
        if mode == "minute":
            step, tap_pos = 10, 0.5
        else:
            step, tap_pos = 1, 0.2
        direction = 0.2 if to_time > now_time else 0.8
        for _ in range(abs(to_time - now_time) // step):
            self.tap_element("one_hour", tap_pos, direction, 0.1)
