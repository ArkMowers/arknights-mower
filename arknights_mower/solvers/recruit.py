import lzma
import pickle
from itertools import combinations
from uuid import uuid4

import cv2
import numpy as np

from arknights_mower.data import (
    agent_profession,
    agent_with_tags,
    recruit_agent,
)
from arknights_mower.models import noto_sans, riic_base_digits
from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.email import recruit_rarity, recruit_template, send_message
from arknights_mower.utils.graph import SceneGraphSolver
from arknights_mower.utils.image import cmatch, cropimg, loadres, thres2
from arknights_mower.utils.log import log_parent_context, logger
from arknights_mower.utils.mastery_recommendation import (
    get_cultivate_characters,
    get_cultivate_snapshot,
)
from arknights_mower.utils.recognize import Recognizer, Scene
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


class RecruitSolver(SceneGraphSolver):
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

        self.normal = loadres("recruit/choose_template/normal")
        self.rare = loadres("recruit/choose_template/rare")

    def run(self):
        self.add_recruit_param()
        unfinished = "failed"
        try:
            super().run()
        except MowerExit:
            unfinished = "stopped"
            raise
        finally:
            self._finish_slot_log(unfinished)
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
        duration = "3小时50分" if choice["level"] == 1 else "9小时"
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

    def transition(self) -> bool:
        slot = self.recruit_index
        parent = getattr(self, "_slot_log_parent", None)
        if parent is not None and parent["slot"] != slot:
            self._finish_slot_log("stopped")
            parent = None
        with log_parent_context(parent):
            finished = self._transition()
        if self.recruit_index != slot:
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

    def _transition(self) -> bool:
        if (scene := self.scene()) == Scene.RECRUIT_MAIN:
            if self.recruit_index > 4:
                logger.info("结束公招")
                return True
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
                if self.recruit_index in self.agent_choose.keys():
                    self._confirm_recruitment()
                logger.debug("%s号招募位：正在招募", self.recruit_index)
                self.recruit_index = self.recruit_index + 1
                return
            elif pos := self.find("recruit/recruit_lock", scope=recruit_lock_scope):
                logger.debug("%s号招募位：尚未解锁", self.recruit_index)
                self._finish_slot_log("completed")
                return True
            elif pos := self.find("recruit/recruit_done", scope=recruit_done_scope):
                logger.debug("%s号招募位：招募完成，领取干员", self.recruit_index)
                with log_parent_context(self._begin_slot_log("准备领取干员")):
                    self.tap(pos)
                return
            elif pos := self.find("recruit/begin_recruit", scope=begin_recruit_scope):
                self.ticket_number = self.get_ticket_number()
                if self.ticket_number == 0:
                    logger.debug(
                        "%s号招募位：招募券0张，跳过空闲栏位", self.recruit_index
                    )
                    self.recruit_index = self.recruit_index + 1
                    return
                with log_parent_context(self._begin_slot_log("检查招募标签")):
                    self.tap(pos)
                    if not self.wait_for_scene_stable(Scene.RECRUIT_TAGS):
                        logger.debug(
                            f"[begin recruit] scene not stable, keep index={self.recruit_index}"
                        )
                return
            else:
                self.sleep()

        elif scene == Scene.RECRUIT_TAGS:
            self.ticket_number = self.get_ticket_number()

            if self.recruit_index not in self.tags.keys() or self.refresh:
                tmp_tags = self.get_recruit_tag()
                if tmp_tags is False:
                    self.back()
                    return
                self.tags[self.recruit_index] = tmp_tags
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

            if self.recruit_index in self.agent_choose.keys():
                if self.agent_choose[self.recruit_index]["level"] == 3:
                    if pos := self.find("recruit/refresh"):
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
                    self.recruit_index = self.recruit_index + 1
                    self.back()
                    return

                # 默认三星招募时长是9：00
                recruit_time_choose = 540
                recruit_result_level = self.agent_choose[self.recruit_index]["level"]
                # 默认一星招募时长是3：50
                if recruit_result_level == 1:
                    recruit_time_choose = 230

                if (
                    self.ticket_number < config.conf.recruitment_permit
                    and recruit_result_level == 3
                ):
                    logger.info(
                        f"{self.recruit_index}号招募位：招募券{self.ticket_number}张，"
                        f"低于三星招募阈值{config.conf.recruitment_permit}张，本次跳过"
                    )
                    self.recruit_index = self.recruit_index + 1
                    self.back()
                    return

                recruit_time = [9, 0]
                if recruit_time_choose == 230:
                    recruit_time = [3, 50]
                elif recruit_time_choose == 460:
                    recruit_time = [7, 40]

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

                # # start recruit
                self.tap_element("recruit/start_recruit")
                if self.wait_for_scene_stable(Scene.RECRUIT_MAIN):
                    self._confirm_recruitment()
                    self.ticket_number = self.ticket_number - 1
                    self.recruit_index = self.recruit_index + 1
                else:
                    logger.debug(
                        f"[start recruit] scene not stable, retry current index={self.recruit_index}"
                    )
                return
            else:
                self.recruit_tags(self.tags[self.recruit_index])
        elif scene == Scene.REFRESH_TAGS:
            self.tap_element("recruit/refresh_comfirm")
            self.sleep(1.0)
            # 等待返回 RECRUIT_MAIN 场景
            for _ in range(5):  # 最多尝试5次
                if (scene := self.scene()) == Scene.RECRUIT_TAGS:
                    self.back()
                    self.sleep(1.0)
                elif scene == Scene.RECRUIT_MAIN:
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

    def recruit_result(self):
        if self.recruit_index in self.result_agent:
            self.tap((950, 150))
            return

        attempt = 1
        remaining_early_reads = 3
        name, retry_soon = self._read_result_name()
        for _ in range(4):
            if name is not None:
                break
            interval = 1
            if retry_soon and remaining_early_reads:
                # 半秒补读之间仍保留每秒一次的常规识别。
                self.sleep(0.5)
                name, _ = self._read_result_name()
                attempt += 1
                if name is not None:
                    break
                remaining_early_reads -= 1
                interval = 0.5
            self.sleep(interval)
            name, retry_soon = self._read_result_name()
            attempt += 1

        if name is None:
            logger.warning(f"连续{attempt}次未能确认公招干员的职业和姓名，结束本次公招")
            self._finish_slot_log("failed")
            self.recog.update()
            return True

        self.result_agent[self.recruit_index] = name
        logger.info(
            f"{self.recruit_index}号招募位：招募获得：{name}",
            extra={"log_agents": [name]},
        )
        self.tap((500, 500))

    def _read_result_name(self) -> tuple[str | None, bool]:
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
        scores = {}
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
            scores[name] = max(score, scores.get(name, 0))
        ranked = sorted(scores, key=scores.get, reverse=True)
        if not ranked:
            return None, False
        name = ranked[0]
        score = scores[name]
        if len(ranked) > 1 and score - scores[ranked[1]] < 0.03:
            return None, False
        winner_profession = agent_profession.get(name)
        if winner_profession in result_professions and winner_profession != profession:
            return None, False
        if score < 0.65:
            return None, score > 0.5
        return name, False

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
            if recruit_result_level == 6 or (
                recruit_result_level == 1 and robot_choice is None
            ):
                logger.debug(
                    "%s号招募位：按当前设置保留%s星标签",
                    self.recruit_index,
                    recruit_result_level,
                )
                logger.info(f"{self.recruit_index}号招募位：保留标签，等待手动选择")
                self.recruit_index = self.recruit_index + 1
                self.back()
                return
            elif recruit_result_level == 5:
                if config.conf.recruit_auto_5 == 2:
                    if (
                        not config.conf.recruit_auto_only5
                        or len(recruit_cal_result) > 1
                    ):
                        logger.debug(
                            "%s号招募位：五星手动策略，唯一组合自动选择=%s，"
                            "等价折叠后组合数=%d",
                            self.recruit_index,
                            config.conf.recruit_auto_only5,
                            len(recruit_cal_result),
                        )
                        logger.info(
                            f"{self.recruit_index}号招募位：保留标签，等待手动选择"
                        )
                        self.recruit_index = self.recruit_index + 1
                        self.back()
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
        up = 520
        down = 740
        left = 530
        right = 1300

        img = self.recog.img[up:down, left:right]
        tags_img = self.split_tags(img)
        tags = {}
        h, w, _ = img.shape

        for index, value in enumerate(tags_img):
            if self.tag_not_choosed(value) is False:
                return False
            max_v = -1
            tag_res = None
            for key in tag_template:
                res = cv2.matchTemplate(
                    value,
                    tag_template[key],
                    cv2.TM_CCORR_NORMED,
                )

                _, max_val, _, _ = cv2.minMaxLoc(res)
                if max_val > max_v:
                    tag_res = {"tag": key, "val": max_val}
                    max_v = max_val
            tag_pos = (
                int(left + (index % 3) * int(w / 3) + 30),
                int(up + int(index / 3) * int(h / 2) + 30),
            )
            tags[tag_res["tag"]] = tag_pos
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
