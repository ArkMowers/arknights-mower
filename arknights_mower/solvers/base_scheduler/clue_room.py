from datetime import datetime, timedelta

import cv2

from arknights_mower.solvers.clue_credit import FriendClueReceiptIncomplete
from arknights_mower.solvers.clue_gift import clue_card_number
from arknights_mower.solvers.record import save_exception
from arknights_mower.solvers.shop import CreditShopIncomplete
from arknights_mower.utils import config, rapidocr
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.datetime import get_server_weekday
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.image import cropimg, loadres, thres2
from arknights_mower.utils.log import logger
from arknights_mower.utils.recognize import Scene
from arknights_mower.utils.scheduler_task import (
    SchedulerTask,
    TaskScope,
    TaskTypes,
    find_next_task,
)


class ClueRoomMixin:
    """读取线索交流时间并执行会客室内的线索操作。"""

    @property
    def party_time(self):
        return self._party_time

    @party_time.setter
    def party_time(self, value):
        self._party_time = value
        if self.op_data is not None:
            current_party_time = getattr(self.op_data, "party_time", None)
            if current_party_time is None or (
                isinstance(current_party_time, datetime)
                and current_party_time <= self._scheduler_now()
            ):
                self.op_data.party_time = value

    def set_detected_party_time(self, value):
        """写入会客室界面确认过的线索交流状态。

        ``party_time`` 的普通 setter 会保留尚未到期的旧值，避免开始刷新时的
        临时清空让依赖它的副表误切换。界面读取结果不是临时状态：读不到倒计时
        表示交流已经结束，必须覆盖旧预测，哪怕旧预测时间仍在未来。
        """
        self._party_time = value
        if self.op_data is not None:
            self.op_data.party_time = value

    def read_party_time(self):
        """读取线索交流结束时间；空倒计时表示交流已经结束。"""
        remaining = self.read_time(((1768, 438), (1902, 480)), None)
        if remaining is None:
            return None
        return self._scheduler_now() + timedelta(seconds=remaining)

    def _clue_receive_credit_capped(self):
        """确认接收页底部显示今日接受信用已达上限。"""
        if self.scene() != Scene.CLUE_RECEIVE:
            return False
        if rapidocr.engine is None:
            rapidocr.initialize_ocr()
        result = rapidocr.engine(
            cropimg(self.recog.img, ((1275, 900), (1920, 975))),
            use_det=True,
            use_cls=False,
            use_rec=True,
        )[0]
        return any(
            score >= 0.9 and "".join(text.split()) == "今日接受信用已达上限"
            for _, text, score in result or []
        )

    def clue_new(self):
        if getattr(self, "_clue_access_record_exhausted", False):
            self.recog.update()
            if not self._clue_access_record_cleared():
                return False
            self._clue_access_record_exhausted = False
        receiving_friend_clue = False
        try:
            settlement_checked = None
            logger.info("基建：线索", extra={"log_group": "clue"})
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            if (
                getattr(self, "_clue_access_record_exhausted", False)
                and not self._clue_access_record_cleared()
            ):
                return False
            self.enter_room("meeting", log_group="clue")

            clue_size = (162, 216)
            clue_top_left = {
                "daily": (1118, 334),
                "receive": (1305, 122),
                "give_away": (30, 208),
                # 摆放线索界面，线索框的左上角
                1: (72, 228),
                2: (374, 334),
                3: (679, 198),
                4: (1003, 265),
                5: (495, 660),
                6: (805, 573),
                7: (154, 608),
            }
            dot_offset = (168, -8)
            main_offset = (425, 0)
            main_time_offset = (443, 257)

            def va(a, b):
                return a[0] + b[0], a[1] + b[1]

            def tl2p(top_left):
                return top_left, va(top_left, clue_size)

            def is_orange(dot):
                orange_dot = (255, 104, 1)
                return all([abs(dot[i] - orange_dot[i]) < 3 for i in range(3)])

            clue_scope = {}
            for index, top_left in clue_top_left.items():
                clue_scope[index] = tl2p(top_left)
            clue_dots = {}
            main_dots = {}
            main_time = {}
            main_scope = {}
            for i in range(1, 8):
                clue_dots[i] = va(clue_top_left[i], dot_offset)
                main_dots[i] = va(clue_dots[i], main_offset)
                main_time[i] = va(clue_top_left[i], main_time_offset)
                main_scope[i] = tl2p(va(clue_top_left[i], main_offset))

            class ClueTaskManager:
                def __init__(self):
                    # 操作顺序：信息板信用、领取每日线索、接收好友线索、摆线索、送线索、更新线索交流结束时间
                    self.task_list = [
                        "message_board",
                        "daily",
                        "receive",
                        "place",
                        "give_away",
                        "party_time",
                    ]
                    self.task = self.task_list[0]

                def complete(self, task):
                    task = task or self.task
                    if task in self.task_list:
                        self.task_list.remove(task)
                    self.task = self.task_list[0] if self.task_list else None

            tm_thres = 0.6

            def clue_cls(scope):
                scope_dict = clue_scope if isinstance(scope, str) else main_scope
                img = cropimg(self.recog.img, scope_dict[scope])
                for i in range(1, 8):
                    res = loadres(f"clue/{i}")
                    result = cv2.matchTemplate(img, res, cv2.TM_CCOEFF_NORMED)
                    min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
                    if max_val > tm_thres:
                        return i
                return None

            exit_pos = (1239, 144)

            ctm = ClueTaskManager()

            clue_status = {}
            placed_clues = frozenset()

            def place_index():
                for cl, st in clue_status.items():
                    if st in ["available", "self", "available_self_only"]:
                        return cl, st
                return None, None

            def detect_unlock():
                unlock_pos = self.find("clue/button_unlock")
                if unlock_pos is None:
                    return None
                color = self.get_color(self.get_pos(unlock_pos))
                if all(color > [252] * 3):
                    return unlock_pos
                return None

            while ctm.task:
                receiving_friend_clue = False
                scene = self.scene()

                if scene == Scene.INFRA_DETAILS:
                    logger.debug("INFRA_DETAILS", extra={"log_group": "clue"})
                    if ctm.task == "message_board":
                        if not config.conf.clue_message_board_enable:
                            self._prepare_clue_room()
                            ctm.complete("message_board")
                            continue
                        if self._clue_credit_enabled():
                            if get_server_weekday() == 6:
                                logger.info(
                                    "上周信息板结算将在周一 04:00 过期，准备打开信息板领取，本次不领取本周信用",
                                    extra={"log_group": "clue"},
                                )
                                settlement_checked = self._collect_clue_message_board(
                                    collect_current=False
                                )
                                if (
                                    getattr(
                                        self, "_clue_access_record_exhausted", False
                                    )
                                    and not self._clue_access_record_cleared()
                                ):
                                    return False
                                if not settlement_checked:
                                    self.scene_graph_navigation(Scene.INFRA_MAIN)
                                    if (
                                        getattr(
                                            self, "_clue_access_record_exhausted", False
                                        )
                                        and not self._clue_access_record_cleared()
                                    ):
                                        return False
                                    self.enter_room("meeting", log_group="clue")
                            else:
                                self._prepare_clue_room()
                            ctm.complete("message_board")
                            continue
                        # 普通领取与按需领取共用打开流程，领取规则保持原样。
                        bottom_left = (680, 1000)
                        logger.info(
                            "信息板按需领取未生效，按常规流程打开信息板领取可用信用",
                            extra={"log_group": "clue"},
                        )
                        if self._open_clue_message_board():
                            if collect := self.find("clue/message_board_collect"):
                                logger.info(
                                    "领取信息板信用", extra={"log_group": "clue"}
                                )
                                self.tap(collect)
                                for _ in range(6):
                                    self.sleep(0.5)
                                    self.recog.update()
                                    if not self.find("clue/message_board_collect"):
                                        # 领取后弹「领取物资」确认页，点任意位置关掉
                                        self.tap(bottom_left)
                                        break

                            self.back()
                            # 等淡出结束、确实回到房间详情页再往下走，否则后续的
                            # tap((330, 1000)) 会打在还在淡出的信息板上
                            for _ in range(4):
                                self.recog.update()
                                if self.scene() == Scene.INFRA_DETAILS:
                                    break
                                self.sleep(0.5)
                        if (
                            getattr(self, "_clue_access_record_exhausted", False)
                            and not self._clue_access_record_cleared()
                        ):
                            return False
                        ctm.complete("message_board")
                    elif ctm.task == "party_time":
                        self.wait_product_complete(log_group="clue")
                        if pos := self.find("clue/check_party"):
                            logger.debug("tap", extra={"log_group": "clue"})
                            self.tap(pos)
                        party_time = self.read_party_time()
                        if (
                            party_time is not None
                            and party_time > self._scheduler_now()
                        ):
                            self.set_detected_party_time(party_time)
                            logger.info(
                                f"线索交流结束时间：{self.party_time}",
                                extra={"log_group": "clue"},
                            )
                            if not find_next_task(
                                self.tasks,
                                task_type=TaskTypes.CLUE_PARTY,
                                scope=TaskScope.PENDING,
                            ):
                                self.tasks.append(
                                    SchedulerTask(
                                        time=self._clue_flow_resume_time(
                                            self.party_time
                                        )
                                        or self.party_time - timedelta(milliseconds=1),
                                        task_type=TaskTypes.CLUE_PARTY,
                                    )
                                )
                        else:
                            self.set_detected_party_time(None)
                            logger.info(
                                "线索交流未开启或已结束", extra={"log_group": "clue"}
                            )
                        # party_time 是副表表达式可引用的状态。界面确认状态后立即
                        # 重算，不能等下一轮调度，否则跃跃等会客室副表不会及时触发。
                        self.backup_plan_solver()
                        ctm.complete("party_time")
                    else:
                        # 点击左下角，关闭进驻信息，进入线索界面
                        self.tap((330, 1000))

                elif scene == Scene.CLUE_ACCESS_RECORD:
                    if not self._wait_clue_message_board():
                        self._clue_access_record_exhausted = True
                        return False

                elif scene == Scene.CLUE_MESSAGE_BOARD:
                    # 停在信息板页面上：退回房间详情，后面的任务都在那里继续。
                    # 兜底用——message_board 分支正常会自己退出来，这里接住
                    # 淡出中途被识别成信息板、或者上一次没退干净的情况
                    logger.debug("CLUE_MESSAGE_BOARD", extra={"log_group": "clue"})
                    self.back()

                elif scene == Scene.INFRA_CONFIDENTIAL:
                    logger.debug("INFRA_CONFIDENTIAL", extra={"log_group": "clue"})
                    if ctm.task == "message_board":
                        # 进房后可能已在线索板，先返回房间处理信息板，再继续领取和摆放。
                        self.back()
                    elif ctm.task == "daily":
                        # 检查是否领过线索
                        daily_scope = ((1815, 200), (1895, 250))
                        if self.find("clue/badge_new", scope=daily_scope):
                            self.tap((1800, 270))
                        else:
                            ctm.complete("daily")
                    elif ctm.task == "receive":
                        receive_scope = ((1815, 360), (1895, 410))
                        if self.find("clue/badge_new", scope=receive_scope):
                            self.ctap((1800, 430))
                        else:
                            ctm.complete("receive")
                    elif ctm.task == "place":
                        if fast_place := self.find("clue/fast_place"):
                            logger.info("快速摆放线索", extra={"log_group": "clue"})
                            self.tap(fast_place, interval=2)
                            if unlock_pos := detect_unlock():
                                self.tap(unlock_pos)
                        ctm.complete("place")
                    elif ctm.task == "give_away":
                        observed_placed = self._read_placed_clue_numbers()
                        # 取帧时可能已进入赠送页，不能用非线索板的空结果覆盖已确认编号。
                        if observed_placed is None:
                            logger.debug(
                                "读取板上编号时页面已切换，保留上次结果：%s",
                                sorted(placed_clues),
                                extra={"log_group": "clue"},
                            )
                            continue
                        placed_clues = observed_placed
                        logger.debug(
                            "线索板已摆放编号：%s",
                            sorted(placed_clues),
                            extra={"log_group": "clue"},
                        )
                        self.ctap((1799, 578))
                    elif ctm.task == "party_time":
                        self.back()

                elif scene == Scene.CLUE_DAILY:
                    logger.debug("CLUE_DAILY", extra={"log_group": "clue"})
                    if not self.find(
                        "clue/icon_notification", scope=((1400, 0), (1920, 400))
                    ) and (clue := clue_cls("daily")):
                        logger.info(
                            f"领取今日线索（{clue}号）", extra={"log_group": "clue"}
                        )
                        self.tap_element("clue/button_get")
                        ctm.complete("daily")
                    else:
                        # 今日线索已领取，点X退出
                        self.tap((1484, 152))

                elif scene == Scene.CLUE_RECEIVE:
                    logger.debug("CLUE_RECEIVE", extra={"log_group": "clue"})
                    if ctm.task != "receive":
                        self.ctap(exit_pos)
                        continue
                    receiving_friend_clue = True
                    self.wait_product_complete(log_group="clue")
                    if self.scene() != Scene.CLUE_RECEIVE:
                        continue
                    if clue := clue_cls("receive"):
                        # 接收页的板位左移，须确认七张真实卡片，空槽数字不算已填满。
                        board_full = all(
                            clue_card_number(
                                cropimg(
                                    self.recog.img,
                                    (
                                        va(clue_top_left[number], (-16, -16)),
                                        va(clue_top_left[number], (178, 232)),
                                    ),
                                )
                            )
                            == number
                            for number in range(1, 8)
                        )
                        if board_full and self._clue_receive_credit_capped():
                            logger.info(
                                "线索板已填满，今日接受信用已达上限，暂不领取剩余好友线索",
                                extra={"log_group": "clue"},
                            )
                            ctm.complete("receive")
                            self.tap(exit_pos)
                            continue
                        name_scope = ((1580, 220), (1880, 255))
                        name_img = cropimg(self.recog.gray, name_scope)
                        name_img = cv2.copyMakeBorder(
                            name_img, 48, 48, 48, 48, cv2.BORDER_REPLICATE
                        )
                        sender_rows = rapidocr.engine(
                            name_img,
                            use_det=True,
                            use_cls=False,
                            use_rec=True,
                        )[0]
                        name = (sender_rows[0][1] or "").strip() if sender_rows else ""
                        logger.info(
                            f"接收{name or '好友'}的{clue}号线索",
                            extra={"log_group": "clue"},
                        )
                        self.tap(name_scope)
                    else:
                        ctm.complete("receive")
                        self.tap(exit_pos)

                elif scene == Scene.CLUE_PLACE:
                    logger.debug("CLUE_PLACE", extra={"log_group": "clue"})
                    cl, st = place_index()
                    if cl is None:
                        if unlock_pos := detect_unlock():
                            self.tap(unlock_pos)
                        else:
                            ctm.complete("place")
                            self.tap(exit_pos)
                        continue
                    if self.get_color((1328 + 77 * cl, 114))[0] < 150:
                        # 右上角 1-7
                        self.tap(clue_scope[cl])
                        continue
                    receive = st in ["available", "self"]
                    filter_receive = (1900, 45)
                    filter_self = (1610, 70)
                    filter_pos = filter_receive if receive else filter_self
                    if not all(self.get_color(filter_pos) > [252] * 3):
                        self.tap(filter_pos)
                        continue
                    clue_pos = ((1305, 208), (1305, 503), (1305, 797))
                    clue_list = []
                    for cp in clue_pos:
                        clue_img = cropimg(self.recog.img, tl2p(cp))
                        res = loadres(f"clue/{cl}")
                        result = cv2.matchTemplate(clue_img, res, cv2.TM_CCOEFF_NORMED)
                        min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
                        if max_val > tm_thres:
                            name_scope = (va(cp, (274, 99)), va(cp, (580, 134)))
                            name_img = cropimg(self.recog.gray, name_scope)
                            name_img = cv2.copyMakeBorder(
                                name_img, 48, 48, 48, 48, cv2.BORDER_REPLICATE
                            )
                            name = rapidocr.engine(
                                name_img,
                                use_det=True,
                                use_cls=False,
                                use_rec=True,
                            )[0][0][1]
                            if name:
                                name = name.strip()
                            time_scope = (va(cp, (45, 222)), va(cp, (168, 255)))
                            time_hsv = cropimg(self.recog.img, time_scope)
                            time_hsv = cv2.cvtColor(time_hsv, cv2.COLOR_RGB2HSV)
                            if 165 < time_hsv[0][0][0] < 175:
                                time_img = thres2(
                                    cropimg(self.recog.gray, time_scope), 180
                                )
                                time_img = cv2.copyMakeBorder(
                                    time_img, 48, 48, 48, 48, cv2.BORDER_REPLICATE
                                )
                                time = rapidocr.engine(
                                    time_img,
                                    use_det=True,
                                    use_cls=False,
                                    use_rec=True,
                                )[0][0][1]
                                if time:
                                    time = time.strip()
                            else:
                                time = None
                            clue_list.append(
                                {"name": name, "time": time, "scope": tl2p(cp)}
                            )
                        else:
                            break
                    if clue_list:
                        list_name = "接收库" if receive else "自有库"
                        logger.debug(
                            f"{cl}号线索{list_name}：{clue_list}",
                            extra={"log_group": "clue"},
                        )
                        selected = None
                        for c in clue_list:
                            if c["time"]:
                                selected = c
                                break
                        selected = selected or clue_list[0]
                        remaining_days = (
                            (selected["time"] or "").removeprefix("剩余").strip()
                        )
                        logger.info(
                            f"准备从{list_name}选取{cl}号线索，来源："
                            f"{selected['name'] or '未识别'}"
                            + (
                                f"，剩余天数：{remaining_days}"
                                if remaining_days
                                else ""
                            ),
                            extra={"log_group": "clue"},
                        )
                        self.tap(selected["scope"])
                        if clue_status[cl] == "available":
                            clue_status[cl] = "friend"
                        elif clue_status[cl] == "available_self_only":
                            clue_status[cl] = "self_only"
                        elif clue_status[cl] == "self":
                            clue_status[cl] = "friend"
                        else:
                            clue_status[cl] = None
                    else:
                        if clue_status[cl] == "available":
                            clue_status[cl] = "available_self_only"
                        elif clue_status[cl] == "available_self_only":
                            clue_status[cl] = None
                        elif clue_status[cl] == "self":
                            clue_status[cl] = "self_only"
                        else:
                            clue_status[cl] = None

                elif scene == Scene.CLUE_GIVE_AWAY:
                    self.wait_product_complete(log_group="clue")
                    self.recog.update()
                    capacity = self._read_clue_gift_capacity()
                    if capacity is not None:
                        self.clue_count = capacity[0]
                    give_away_true = self.leifeng_mode or (
                        capacity is not None and capacity[0] > self.clue_count_limit
                    )
                    if give_away_true and (
                        fast_giveaway := self.find("clue/fast_giveaway")
                    ):
                        logger.info("快速送出线索", extra={"log_group": "clue"})
                        self.tap(fast_giveaway)
                    self._give_one_placed_clue(placed_clues)
                    ctm.complete("give_away")
                    self.tap((1868, 54))

                elif scene == Scene.CLUE_SUMMARY:
                    logger.debug("CLUE_SUMMARY", extra={"log_group": "clue"})
                    self.back()
                elif scene == Scene.INFRA_ARRANGE_ORDER:
                    self.back()
                elif scene in self.waiting_scene:
                    logger.debug("waiting_scene", extra={"log_group": "clue"})
                    self.waiting_solver()

                else:
                    self.scene_graph_navigation(Scene.INFRA_MAIN)
                    if (
                        getattr(self, "_clue_access_record_exhausted", False)
                        and not self._clue_access_record_cleared()
                    ):
                        return False
                    self.enter_room("meeting", log_group="clue")
            if self._clue_credit_enabled():
                shop_result = self._run_clue_shop(settlement_checked=settlement_checked)
            else:
                shop_result = self._run_clue_shop()
            if shop_result is False:
                return False
        except CreditShopIncomplete:
            raise
        except (MowerExit, DeviceRecoveryError, SharedADBError):
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e, extra={"log_group": "clue"})
            if receiving_friend_clue:
                raise FriendClueReceiptIncomplete(f"接收好友线索中断：{e}") from e
            return
