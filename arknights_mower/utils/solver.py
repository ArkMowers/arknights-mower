import random
import time
from abc import abstractmethod
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Literal, Optional, Tuple

import cv2
import numpy as np

from arknights_mower.data import scene_list
from arknights_mower.utils import config
from arknights_mower.utils import typealias as tp
from arknights_mower.utils.csleep import MowerExit, csleep
from arknights_mower.utils.device.adb_client.const import KeyCode
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.email import send_message
from arknights_mower.utils.image import cropimg
from arknights_mower.utils.log import logger
from arknights_mower.utils.network_adaptation import (
    ADAPTIVE_WAIT_SCENES,
    MAX_COMPENSATION_SECONDS,
    get_network_adaptation,
)
from arknights_mower.utils.operation_timing import timed_step
from arknights_mower.utils.recognize import (
    NetworkWaitGuard,
    RecognizeError,
    Recognizer,
    Scene,
    captcha_panel_scope,
)
from arknights_mower.utils.scene_recovery import (
    SceneRecoveryExhausted,
    claim_scene_restart,
)
from arknights_mower.utils.swipe import DEFAULT_SWIPE_MS_PER_100PX, noinertia_path
from arknights_mower.utils.traceback import caller_info


class StrategyError(Exception):
    """Strategy Error"""

    pass


# 登录流程里的单按钮确认框（如“获取网络配置失败，请重新登录”）会把界面送回登录页，
# 再次登录后可能原样弹出。每次确认前按此表等待（秒）；超出表长则放弃本轮导航，
# 避免无限重试登录服务器。总等待约 165 秒。
LOGIN_CONFIRM_BACKOFF = (0, 0, 15, 30, 60, 60)


class ObservationTimeout(RecognizeError):
    """本轮操作结果观察已达到调用方给定的截止时间。"""


class BaseSolver:
    """Base class, provide basic operation"""

    tap_info = None, None
    waiting_scene = [
        Scene.CONNECTING,
        Scene.UNKNOWN,
        Scene.LOADING,
        Scene.STARTUP_LOADING,
        Scene.LOGIN_LOADING,
        Scene.LOGIN_MAIN_NOENTRY,
        Scene.OPERATOR_ONGOING,
    ]

    def __init__(
        self,
        device: Device | None = None,
        recog: Recognizer | None = None,
        *,
        connection_retries: int = 3,
    ) -> None:
        # self.device = device if device is not None else (recog.device if recog is not None else Device())
        if device is None and recog is not None:
            raise RuntimeError
        if device is not None:
            self.device = device
        else:
            self.device = Device.create(connection_retries=connection_retries)

        self.recog = recog if recog is not None else Recognizer(self.device)

    def run(self) -> None:
        self.check_current_focus()
        retry_times = config.MAX_RETRYTIME
        result = None
        start_time = datetime.now()
        recruit_timeout_limit = 300  # 获取超时限制 300s
        from arknights_mower.solvers.recruit import RecruitSolver

        while retry_times > 0:
            try:
                if isinstance(self, RecruitSolver):
                    if datetime.now() - start_time > timedelta(
                        seconds=recruit_timeout_limit
                    ):
                        raise Exception("任务超时,强制停止")
                result = self.transition()
                if result:
                    return result
            except (MowerExit, ObservationTimeout, SceneRecoveryExhausted):
                raise
            except RecognizeError as e:
                logger.exception(
                    f"识别出了点小差错 qwq: {e}",
                    extra={"archive_screenshots": False},
                )
                retry_times -= 1
                self.sleep(3)
                continue
            except Exception as e:
                logger.exception(e)
                raise e
            retry_times = config.MAX_RETRYTIME
            # transition() 既没点屏幕也没等待就返回时，缓存不会被清掉（清理写在
            # sleep 里）。下一次 get_scene 仍返回旧场景，比如 tap_element 找不到
            # 元素直接返回 False，while 就会一直空转下去。这里补上清理。
            self.recog.update()

    @abstractmethod
    def transition(self) -> bool:
        # the change from one state to another is called transition
        return True  # means task completed

    def get_color(self, pos: tp.Coordinate) -> tp.Pixel:
        """get the color of the pixel"""
        return self.recog.color(pos[0], pos[1])

    @staticmethod
    def get_pos(
        poly: tp.Location, x_rate: float = 0.5, y_rate: float = 0.5
    ) -> tp.Coordinate:
        """get the pos form tp.Location"""
        if poly is None:
            raise RecognizeError("poly is empty")
        elif len(poly) == 4:
            # tp.Rectangle
            x = (
                poly[0][0] * (1 - x_rate)
                + poly[1][0] * (1 - x_rate)
                + poly[2][0] * x_rate
                + poly[3][0] * x_rate
            ) / 2
            y = (
                poly[0][1] * (1 - y_rate)
                + poly[3][1] * (1 - y_rate)
                + poly[1][1] * y_rate
                + poly[2][1] * y_rate
            ) / 2
        elif len(poly) == 2 and isinstance(poly[0], (list, tuple)):
            # tp.Scope
            x = poly[0][0] * (1 - x_rate) + poly[1][0] * x_rate
            y = poly[0][1] * (1 - y_rate) + poly[1][1] * y_rate
        else:
            # tp.Coordinate
            x, y = poly
        return (int(x), int(y))

    @contextmanager
    def observation_deadline(self, deadline):
        """让嵌套读屏、等待和必要导航共用一个单调截止时间。"""
        previous = self.__dict__.get("_observation_deadline")
        self._observation_deadline = (
            deadline if previous is None else min(previous, deadline)
        )
        try:
            yield
        finally:
            if previous is None:
                self.__dict__.pop("_observation_deadline", None)
            else:
                self._observation_deadline = previous

    def _observation_remaining(self):
        deadline = self.__dict__.get("_observation_deadline")
        if deadline is None:
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ObservationTimeout("操作结果观察已超时")
        return remaining

    def pace_login_confirm(self, visit: int) -> None:
        """限制同一次导航或登录中确认框的重试：先退避等待，超限后放弃本轮。

        :param visit: 本次调用内第几次遇到确认框，从 1 开始。
        """
        if visit > len(LOGIN_CONFIRM_BACKOFF):
            message = (
                f"登录流程已连续 {visit - 1} 次遇到确认框，疑似获取网络配置失败，"
                "本轮放弃重试登录"
            )
            send_message(
                message,
                subject="登录反复弹出确认框",
                level="ERROR",
                archive_screenshots=True,
                screenshot_source=getattr(self, "device", None),
            )
            raise StrategyError(message)
        wait = LOGIN_CONFIRM_BACKOFF[visit - 1]
        if wait:
            logger.warning(f"登录流程第 {visit} 次遇到确认框，等待 {wait} 秒后再确认")
            self.sleep(wait)

    def sleep(self, interval: float = 1) -> None:
        """sleeping for a interval"""
        remaining = self._observation_remaining()
        if remaining is not None:
            interval = min(interval, remaining)
        csleep(interval)
        self.recog.update()
        self._observation_remaining()

    def input(self, referent: str, input_area: tp.Scope, text: str = None) -> None:
        """input text"""
        logger.debug(f"input: {referent} {input_area}")
        self.device.tap(self.get_pos(input_area))
        time.sleep(0.5)
        if text is None:
            text = input(referent).strip()
        self.device.send_text(str(text))
        self.device.tap((0, 0))

    def find(
        self,
        res: tp.Res,
        draw: bool = False,
        scope: tp.Scope = None,
        thres: int = None,
        judge: bool = True,
        strict: bool = False,
        score=0.0,
    ) -> tp.Scope:
        self._observation_remaining()
        return self.recog.find(res, draw, scope, thres, judge, strict, score)

    @timed_step("tap")
    def tap(
        self,
        poly: tp.Location,
        x_rate: float = 0.5,
        y_rate: float = 0.5,
        interval: float = 1,
    ) -> None:
        """tap"""
        if config.stop_mower.is_set():
            raise MowerExit
        self._observation_remaining()
        pos = self.get_pos(poly, x_rate, y_rate)
        self.device.tap(pos)
        if interval > 0:
            self.sleep(interval)

    def ctap(self, pos: tp.Location, max_seconds: int = 10):
        id = caller_info()
        logger.debug(id)
        now = datetime.now()
        lid, ltime = self.tap_info
        if lid != id or (lid == id and now - ltime > timedelta(seconds=max_seconds)):
            self.tap_info = id, now
            self.tap(pos)
        else:
            self.sleep()

    def check_current_focus(self):
        self.recog.check_current_focus()

    def restart_game(self):
        self._observation_remaining()
        self.recog.__dict__.pop("_network_wait_episode", None)
        self.device.exit()
        self._observation_remaining()
        self.device.launch()
        self.recog.update()

    def tap_element(
        self,
        element_name: tp.Res,
        x_rate: float = 0.5,
        y_rate: float = 0.5,
        interval: float = 1,
        score: float = 0.0,
        draw: bool = False,
        scope: tp.Scope = None,
        judge: bool = True,
        thres: Optional[int] = None,
    ) -> bool:
        """tap element，找不到时返回 False 而不报错"""
        element = self.find(
            element_name, draw, scope, judge=judge, score=score, thres=thres
        )
        if element is None:
            return False
        self.tap(element, x_rate, y_rate, interval)
        return True

    def tap_index_element(
        self,
        name: Literal[
            "friend",
            "infrastructure",
            "mission",
            "recruit",
            "shop",
            "terminal",
            "warehouse",
            "headhunting",
            "mail",
        ],
    ):
        pos = {
            "friend": (544, 862),  # 好友
            "infrastructure": (1410, 870),  # 基建
            "mission": (1201, 904),  # 任务
            "recruit": (1507, 774),  # 公开招募
            "shop": (1251, 727),  # 采购中心
            "terminal": (1458, 297),  # 终端
            "warehouse": (1788, 973),  # 仓库
            "headhunting": (1749, 783),  # 干员寻访
            "mail": (292, 62),  # 邮件
        }
        self.ctap(pos[name])

    def tap_nav_element(
        self,
        name: Literal[
            "index",
            "operator",
            "terminal",
            "infrastructure",
            "recruit",
            "headhunting",
            "shop",
            "mission",
            "friend",
        ],
    ):
        pos = {
            "index": (140, 365),  # 首页
            "operator": (460, 365),  # 干员
            "terminal": (793, 163),  # 终端
            "infrastructure": (1030, 163),  # 基建
            "recruit": (1435, 365),  # 公开招募
            "headhunting": (1623, 364),  # 干员寻访
            "shop": (1804, 362),  # 采购中心
            "mission": (1631, 53),  # 任务
            "friend": (1801, 53),  # 好友
        }
        self.ctap(pos[name])

    def tap_terminal_button(
        self,
        name: Literal[
            "main",
            "main_theme",
            "collection",
            "regular",
            "longterm",
            "contract",
        ],
    ):
        icons = {
            "main": "terminal_tab/main",
            "main_theme": "terminal_tab/main_theme",
            "collection": "collection_small",
            "regular": "terminal_tab/regular",
            "longterm": "terminal_tab/longterm",
            "contract": "terminal_tab/contract",
        }
        score, position = self.template_match(icons[name], ((0, 960), (1920, 1050)))
        if score < 0.9:
            raise RecognizeError(f"未识别到终端分页图标：{name}")
        self.ctap(position)

    def template_match(
        self,
        res: str,
        scope: Optional[tp.Scope] = None,
        method: int = cv2.TM_CCOEFF_NORMED,
    ) -> Tuple[float, tp.Scope]:
        return self.recog.template_match(res, scope, method)

    def swipe(
        self,
        start: tp.Coordinate,
        movement: tp.Coordinate,
        duration: int = 100,
        interval: float = 1,
    ) -> None:
        """swipe"""
        if config.stop_mower.is_set():
            raise MowerExit
        end = (start[0] + movement[0], start[1] + movement[1])
        self.device.swipe(start, end, duration=duration)
        if interval > 0:
            self.sleep(interval)

    def swipe_only(
        self,
        start: tp.Coordinate,
        movement: tp.Coordinate,
        duration: int = 100,
        interval: float = 1,
    ) -> None:
        """swipe only, no rebuild and recapture"""
        if config.stop_mower.is_set():
            raise MowerExit
        end = (start[0] + movement[0], start[1] + movement[1])
        self.device.swipe(start, end, duration=duration)
        if interval > 0:
            csleep(interval)

    # def swipe_seq(self, points: list[tp.Coordinate], duration: int = 100, interval: float = 1, rebuild: bool = True) -> None:
    #     """ swipe with point sequence """
    #     self.device.swipe(points, duration=duration)
    #     if interval > 0:
    #         self.sleep(interval, rebuild)

    # def swipe_move(self, start: tp.Coordinate, movements: list[tp.Coordinate], duration: int = 100, interval: float = 1, rebuild: bool = True) -> None:
    #     """ swipe with start and movement sequence """
    #     points = [start]
    #     for move in movements:
    #         points.append((points[-1][0] + move[0], points[-1][1] + move[1]))
    #     self.device.swipe(points, duration=duration)
    #     if interval > 0:
    #         self.sleep(interval, rebuild)

    @timed_step("swipe")
    def swipe_noinertia(
        self,
        start: tp.Coordinate,
        movement: tp.Coordinate,
        duration: int = DEFAULT_SWIPE_MS_PER_100PX,
        interval: float = 0.2,
        *,
        retry: bool = False,
        capture: bool = False,
    ) -> None:
        """无惯性滑动；调用方确认未生效后可用 retry=True 延长拖动。

        本接口只执行一次手势，不根据截图差异自动重复操作。
        """
        if config.stop_mower.is_set():
            raise MowerExit
        points, durations = noinertia_path(start, movement, duration, retry=retry)
        frame = self.device.swipe_ext(
            points,
            durations=durations,
            up_wait=400,
            **({"capture": True} if capture else {}),
        )
        if interval > 0:
            self.sleep(interval)
        else:
            self.recog.update()
        if capture:
            self.recog.set_frame(frame)

    def back(self, interval: float = 1) -> None:
        """send back keyevent"""
        self._observation_remaining()
        self.device.send_keyevent(KeyCode.KEYCODE_BACK)
        self.sleep(interval)

    def scene(self) -> int:
        """get the current scene in the game"""
        return self.recog.get_scene()

    def ra_scene(self) -> int:
        """
        生息演算场景识别
        """
        return self.recog.get_ra_scene()

    def sf_scene(self) -> int:
        """
        隐秘战线场景识别
        """
        return self.recog.get_sf_scene()

    def sss_scene(self) -> int:
        """
        保全导航场景识别
        """
        return self.recog.get_sss_scene()

    def train_scene(self) -> int:
        """
        训练室场景识别
        """
        return self.recog.get_train_scene()

    def factory_scene(self) -> int:
        """
        加工站场景识别
        """
        return self.recog.get_factory_scene()

    def is_login(self):
        """check if you are logged in"""
        return not (
            (scene := self.scene()) // 100 == 1 or scene // 100 == 99 or scene == -1
        )

    def solve_captcha(self, refresh=False):
        img_scope = captcha_panel_scope(self.recog.gray)
        if img_scope is None:
            logger.info("未确认验证码面板，等待场景重新识别")
            return
        if refresh:
            logger.info("刷新验证码")
            (x0, y0), (_, y1) = img_scope
            height = y1 - y0
            self.tap((x0 + int(height * 0.189), y0 + int(height * 0.916)), interval=3)
            img_scope = captcha_panel_scope(self.recog.gray)
            if img_scope is None:
                logger.info("刷新后未确认验证码面板，等待场景重新识别")
                return
        offset_x, offset_y = img_scope[0]
        img = cropimg(self.recog.img, img_scope)
        h = img.shape[0]

        def _t(ratio):
            return int(h * ratio)

        def _p(ratio_x, ratio_y):
            return _t(ratio_x), _t(ratio_y)

        left_part = cropimg(img, (_p(0.032, 0.032), _p(0.202, 0.591)))
        hsv = cv2.cvtColor(left_part, cv2.COLOR_RGB2HSV)
        mask = cv2.inRange(hsv, (25, 0, 0), (35, 255, 255))

        tpl_width = _t(0.148)
        tpl_height = _t(0.135)
        tpl_border = _t(0.0056)
        tpl_padding = _t(0.018)
        tpl = np.zeros((tpl_height, tpl_width), np.uint8)
        tpl[:] = (255,)
        tpl[
            tpl_border : tpl_height - tpl_border,
            tpl_border : tpl_width - tpl_border,
        ] = (0,)

        result = cv2.matchTemplate(mask, tpl, cv2.TM_SQDIFF, None, tpl)
        min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
        x, y = min_loc

        source_p = (
            (x + tpl_padding, y + tpl_padding),
            (x + tpl_width - tpl_padding, y + tpl_height - tpl_padding),
        )
        source = cropimg(left_part, source_p)
        mask = cropimg(mask, source_p)
        right_part = cropimg(
            img,
            (
                (_t(0.201), _t(0.032) + source_p[0][1]),
                (_t(0.94), _t(0.032) + source_p[1][1]),
            ),
        )

        for _y in range(source.shape[0]):
            for _x in range(source.shape[1]):
                for _c in range(source.shape[2]):
                    source[_y, _x, _c] = np.clip(source[_y, _x, _c] * 0.7 - 23, 0, 255)

        mask = cv2.bitwise_not(mask)
        result = cv2.matchTemplate(right_part, source, cv2.TM_SQDIFF_NORMED, None, mask)
        min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
        x = _t(0.201) + min_loc[0] - _t(0.032) - x - tpl_padding + _t(0.128)
        x += random.choice([-4, -3, -2, 2, 3, 4])

        def _rb(R, r):
            return random.random() * _t(R) + _t(r)

        btn_x = _rb(0.1, 0.01)
        start = offset_x + btn_x + _t(0.128), offset_y + _rb(0.1, 0.01) + _t(0.711)
        end = offset_x + btn_x + x, offset_y + _rb(0.1, 0.01) + _t(0.711)
        p1 = end[0] + _rb(0.1, 0.02), end[1] + _rb(0.05, 0.02)
        p2 = end[0] + _rb(0.1, 0.02), end[1] + _rb(0.05, 0.02)

        logger.info("滑动验证码")
        self.device.swipe_ext(
            (start, p1, p2, end, end),
            durations=[
                random.randint(400, 600),
                random.randint(200, 300),
                random.randint(200, 300),
                random.randint(200, 300),
            ],
        )

    def bilibili(self):
        """B服登录/隐私政策界面点击确认/同意"""
        img = cv2.cvtColor(self.recog.img, cv2.COLOR_RGB2HSV)
        img = cv2.inRange(img, (96, 150, 0), (100, 255, 255))
        contours, _ = cv2.findContours(img, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        rect = [cv2.boundingRect(c) for c in contours]
        if len(rect) == 0:
            self.sleep()
            return
        rect.sort(key=lambda c: c[2], reverse=True)
        x, y, w, h = rect[0]
        self.tap(((x, y), (x + w, y + h)))

    def retry_cancelled_login(self, attempt: int) -> None:
        if attempt > config.MAX_RETRYTIME:
            raise StrategyError("登录被取消，已达到本轮重试登录次数上限")
        if not (
            self.find("double_confirm/main")
            and self.find("double_confirm/login_cancelled")
            and (button := self.find("double_confirm/retry_login"))
        ):
            raise RecognizeError("登录取消弹窗或重试登录按钮已变化")
        logger.info("登录被取消，第 %s 次重试登录", attempt)
        self.tap(button)

    def login(self):
        """
        登录进游戏
        """
        retry_times = config.MAX_RETRYTIME
        cancelled_login_attempts = 0
        confirm_visits = 0
        while retry_times and not self.is_login():
            try:
                if (scene := self.scene()) == Scene.LOGIN_CANCELLED:
                    cancelled_login_attempts += 1
                    self.retry_cancelled_login(cancelled_login_attempts)
                elif scene == Scene.LOGIN_START:
                    # 应对两种情况：
                    # 1. 点击左上角“网络检测”后出现“您即将进行一次网络拨测，该操作将采集您的网络状态并上报，点击确认继续”，点x
                    # 2. 点击左上角“清除缓存”之后取消
                    self.tap((665, 741))
                elif scene == Scene.LOGIN_NEW:
                    self.tap_element("login_new")
                elif scene == Scene.LOGIN_BILIBILI:
                    self.bilibili()
                elif scene == Scene.LOGIN_BILIBILI_PRIVACY:
                    self.bilibili()
                elif scene == Scene.LOGIN_QUICKLY:
                    self.tap_element("login_awake")
                elif scene == Scene.LOGIN_MAIN:
                    self.tap_element("login_account", 0.25)
                elif scene == Scene.LOGIN_REGISTER:
                    self.back(2)
                elif scene == Scene.LOGIN_CAPTCHA:
                    # 优先尝试点选验证码求解器
                    from arknights_mower.solvers.captcha_solver import (
                        CaptchaClickSolver,
                    )

                    click_solver = CaptchaClickSolver(self.device, self.recog)
                    click_solver.run()
                    # 如果点选求解后场景未变，回退到滑动验证码
                    if self.scene() == Scene.LOGIN_CAPTCHA:
                        captcha_times = 3
                        while captcha_times > 0:
                            self.solve_captcha(captcha_times < 3)
                            self.sleep(5)
                            if self.scene() == Scene.LOGIN_CAPTCHA:
                                captcha_times -= 1
                            else:
                                break
                        if captcha_times <= 0:
                            send_message(
                                "验证码自动滑动失败，退出游戏，停止运行mower",
                                subject="滑动验证码自动求解失败",
                                level="ERROR",
                                archive_screenshots=True,
                                screenshot_source=getattr(self, "device", None),
                            )
                            self.device.exit()
                            config.stop_mower.set()
                            raise MowerExit("验证码自动滑动失败，已停止运行")
                elif scene == Scene.LOGIN_INPUT:
                    input_area = self.find("login_username")
                    if input_area is not None:
                        self.input("Enter username: ", input_area, config.USERNAME)
                    input_area = self.find("login_password")
                    if input_area is not None:
                        self.input("Enter password: ", input_area, config.PASSWORD)
                    self.tap_element("login_button")
                elif scene == Scene.LOGIN_ANNOUNCE:
                    self.tap_element("login_iknow")
                elif scene in self.waiting_scene:
                    self.waiting_solver()
                elif scene == Scene.CONFIRM:
                    confirm_visits += 1
                    self.pace_login_confirm(confirm_visits)
                    self.tap((960, 740))
                elif scene == Scene.LOGIN_CADPA_DETAIL:
                    self.back(2)
                elif scene == Scene.UNKNOWN:
                    raise RecognizeError("Unknown scene")
                else:
                    raise RecognizeError("Unanticipated scene")
            except MowerExit:
                raise
            except RecognizeError as e:
                logger.exception(
                    f"识别出了点小差错 qwq: {e}",
                    extra={"archive_screenshots": False},
                )
                retry_times -= 1
                self.sleep(3)
                continue
            except Exception as e:
                logger.exception(e)
                raise e
            retry_times = config.MAX_RETRYTIME

        if not self.is_login():
            raise StrategyError

    def get_navigation(self):
        """
        判断是否存在导航栏，若存在则打开
        """
        retry_times = config.MAX_RETRYTIME
        while retry_times:
            if self.scene() == Scene.NAVIGATION_BAR:
                return True
            elif not self.tap_element("nav_button"):
                return False
            retry_times -= 1

    def to_operator_list(self) -> bool:
        """通过导航栏进入干员列表，确认排序页签后交接设备。"""
        from arknights_mower.utils import rapidocr

        if not self.get_navigation():
            return False
        self.tap_nav_element("operator")
        if not self.wait_for_scene_stable(timeout_seconds=5, interval_seconds=0.2):
            return False
        if self.find("nav_bar") or self.find("connecting"):
            return False
        if rapidocr.engine is None:
            rapidocr.initialize_ocr()
        # 对应 MAA 干员列表排序页签的标准画面区域。
        result, _ = rapidocr.engine(
            self.recog.img[0:204, 1174:1436],
            use_det=True,
            use_cls=False,
            use_rec=True,
        )
        return any(
            str(item[1]).strip() in {"等级", "稀有度", "获取时间"}
            and float(item[2]) >= 0.8
            for item in result or []
        )

    def back_to_infrastructure(self):
        if hasattr(self, "scene_graph_navigation"):
            self.scene_graph_navigation(Scene.INFRA_MAIN)
            return
        self.back_to_index()
        self.tap_index_element("infrastructure")

    def dismiss_clue_access_record(self):
        """关闭已确认的访问记录一次，在有限帧内核实弹窗消失。"""
        if self.scene() != Scene.CLUE_ACCESS_RECORD:
            return True
        if getattr(self, "_clue_access_record_exhausted", False):
            return False
        self.tap((960, 540))
        for _ in range(4):
            self.recog.update()
            scene = self.scene()
            if scene != Scene.CLUE_ACCESS_RECORD and scene not in self.waiting_scene:
                return True
            self.sleep(0.5)
        logger.warning(
            "访问记录关闭后仍未消失，结束本次返回",
            extra={"archive_screenshots": True},
        )
        self._clue_access_record_exhausted = True
        return False

    def back_to_index(self):
        """
        返回主页
        """
        logger.info("back to index")
        retry_times = config.MAX_RETRYTIME
        pre_scene = None
        access_record_dismissed = False
        while retry_times and (scene := self.scene()) != Scene.INDEX:
            try:
                if (
                    scene != Scene.CLUE_ACCESS_RECORD
                    and scene not in self.waiting_scene
                ):
                    self._clue_access_record_exhausted = False
                if scene == Scene.CLUE_ACCESS_RECORD:
                    if access_record_dismissed:
                        break
                    access_record_dismissed = True
                    if not self.dismiss_clue_access_record():
                        break
                elif self.get_navigation():
                    self.tap_nav_element("index")
                elif scene == Scene.RIIC_REPORT:
                    self.tap((100, 60))
                elif scene == Scene.ANNOUNCEMENT:
                    self.tap(self.recog.check_announcement())
                elif scene == Scene.MATERIEL:
                    self.tap_element("materiel_ico")
                elif scene // 100 == 1:
                    self.login()
                elif scene == Scene.CONFIRM:
                    self.tap((960, 740))
                elif scene in self.waiting_scene:
                    self.waiting_solver()
                elif scene == Scene.SKIP:
                    self.tap_element("skip")
                elif scene == Scene.OPERATOR_ONGOING:
                    self.sleep(10)
                elif scene == Scene.OPERATOR_FINISH:
                    self.tap((self.recog.w // 2, 10))
                elif scene == Scene.OPERATOR_ELIMINATE_FINISH:
                    self.tap((self.recog.w // 2, 10))
                elif scene in [
                    Scene.DOUBLE_CONFIRM,
                    Scene.EXIT_GAME,
                    Scene.BACK_TO_FRIEND_LIST,
                    Scene.OPERATOR_GIVEUP,
                    Scene.LEAVE_INFRASTRUCTURE,
                    Scene.REFRESH_TAGS,
                ]:
                    self.tap_element("double_confirm/main", x_rate=1)
                elif scene == Scene.RECRUIT_AGENT:
                    self.tap((self.recog.w // 2, self.recog.h // 2))
                elif scene == Scene.MAIL:
                    self.back()
                elif scene == Scene.INFRA_ARRANGE_CONFIRM:
                    self.tap((self.recog.w // 3, self.recog.h - 10))
                elif scene == Scene.UNKNOWN:
                    raise RecognizeError("Unknown scene")
                elif pre_scene is None or pre_scene != scene:
                    pre_scene = scene
                    self.back()
                else:
                    raise RecognizeError("Unanticipated scene")
            except MowerExit:
                raise
            except RecognizeError as e:
                logger.exception(
                    f"识别出了点小差错 qwq: {e}",
                    extra={"archive_screenshots": False},
                )
                retry_times -= 1
                self.sleep(3)
                continue
            except Exception as e:
                logger.exception(e)
                raise e
            retry_times = config.MAX_RETRYTIME

        if self.scene() != Scene.INDEX:
            raise StrategyError

    def to_sss(self, stage_type=None, ec=None):
        """保全导航"""
        stage_type = config.conf.sss.type if stage_type is None else stage_type
        ec = config.conf.sss.ec if ec is None else ec
        logger.info("保全导航")
        start_time = datetime.now()

        while (scene := self.sss_scene()) not in [Scene.SSS_DEPLOY, Scene.SSS_REDEPLOY]:
            if datetime.now() - start_time > timedelta(minutes=1):
                return "保全导航超时"
            try:
                if scene == Scene.INDEX:
                    self.tap_index_element("terminal")
                elif scene == Scene.TERMINAL_MAIN:
                    self.tap_terminal_button("regular")
                elif scene == Scene.TERMINAL_REGULAR:
                    self.tap((1548, 870))
                elif scene == Scene.SSS_MAIN:
                    self.tap((384, 324) if stage_type == 1 else (768, 648))
                elif scene == Scene.SSS_START:
                    self.tap_element("sss/start_button")
                elif scene == Scene.SSS_EC:
                    if ec == 1:
                        ec_x = 576
                    elif ec == 2:
                        ec_x = 960
                    else:
                        ec_x = 1860
                    self.tap((ec_x, 540))
                    self.tap_element("sss/ec_button")
                elif scene == Scene.SSS_DEVICE:
                    self.tap((1824, 1026))
                elif scene == Scene.SSS_SQUAD:
                    self.tap_element("sss/squad_button")
                elif scene == Scene.SSS_GUIDE:
                    self.tap_element("sss/close_button")
                elif scene == Scene.SSS_CONFIRM:
                    self.tap_element("sss/confirm")
                else:
                    self.sleep()
            except MowerExit:
                raise
            except Exception as e:
                logger.exception(f"保全导航出错：{e}")
                self.sleep()
        logger.info(
            f"保全导航成功，用时{(datetime.now() - start_time).total_seconds():.0f}秒"
        )

    def to_reclamation(self, theme, mode):
        """导航到生息演算，直到MAA可接管"""
        logger.info("生息演算导航")
        start_time = datetime.now()

        # 前往终端
        while self.scene() != Scene.TERMINAL_MAIN:
            if self.scene() == Scene.INDEX:
                self.tap_index_element("terminal")
            if datetime.now() - start_time > timedelta(seconds=30):
                raise Exception("导航超时（未到达终端）")
            self.sleep()

        # 长期探索 → 点生息演算入口
        self.tap_terminal_button("longterm")
        self.sleep(3)
        for name in (
            "terminal_longterm_reclamation_algorithm2",
            "terminal_longterm_reclamation_algorithm",
        ):
            pos = self.find(name)
            if pos:
                logger.debug(f"生息演算导航：匹配到 {name}")
                self.tap(pos, interval=2)
                break
        else:
            raise Exception("未匹配到生息演算入口")

        # 等待进入主页
        while not self.find("reclamation/reclamation_main"):
            if datetime.now() - start_time > timedelta(minutes=2):
                raise Exception("导航超时（未进入生息演算主页）")
            self.sleep()

        # Tales 主题
        if theme == "Tales":
            if not self.find("reclamation/reclamation_tales"):
                raise Exception("未找到 Tales 入口")
            self.tap_element("reclamation/reclamation_tales")
            self.sleep(0.5)
            self.tap_element("reclamation/reclamation_main")
            self.sleep(5)
            btn_scope = ((1340, 915), (1875, 1024))
            for _ in range(25):
                s_start = self.recog.score("ra/start_button", scope=btn_scope)
                s_cont = self.recog.score("ra/continue_button", scope=btn_scope)
                sc_start = max(s_start) if s_start else 0
                sc_cont = max(s_cont) if s_cont else 0
                logger.debug(
                    f"生息演算导航：start={sc_start:.4f} continue={sc_cont:.4f}"
                )
                if max(sc_start, sc_cont) > 0.5:
                    if sc_start > sc_cont:
                        logger.info("生息演算导航完成（ra/start_button）")
                        return
                    logger.info("匹配到 continue_button（非当前模式预期）")
                    send_message(
                        "生息演算（MAA）导航失败：未正确选择模式",
                        subject="生息演算导航失败",
                    )
                    raise Exception("生息演算（MAA）导航失败：未正确选择模式")
                self.sleep(1)
            else:
                raise Exception("生息演算（MAA）导航失败：未识别到开始/继续按钮")

        # RelaunchAnchor 主题
        elif theme == "RelaunchAnchor":
            if not self.find("reclamation/reclamation_anchor"):
                raise Exception("未找到 RelaunchAnchor 入口")
            self.tap_element("reclamation/reclamation_anchor")
            self.sleep(0.5)
            self.tap_element("reclamation/reclamation_main")
            for _ in range(30):
                if self.find("reclamation/anchor_start"):
                    break
                self.sleep(1)
            else:
                raise Exception("未能进入 RelaunchAnchor 开始页面")
            self.tap_element("reclamation/anchor_start")
            for _ in range(30):
                s, _ = self.template_match("reclamation/reclamation_anchor_main")
                if s >= 0.45:
                    break
                self.sleep(1)
            else:
                raise Exception("未进入 RelaunchAnchor 主画面")
            # 点击(133,975)进入基地列表，等页面切换后back回来
            for attempt in range(3):
                self.tap((133, 975), interval=1)
                for _ in range(20):
                    if not self.find(
                        "reclamation/reclamation_anchor_main", judge=False
                    ):
                        break
                    self.sleep(0.5)
                self.back()
                self.sleep(0.5)
                for _ in range(20):
                    if self.find("reclamation/reclamation_anchor_main", judge=False):
                        break
                    self.sleep(0.5)
                # 滑动找到基地入口
                for _ in range(5):
                    self.swipe((65, 670), (0, 160), duration=500)
                    self.sleep(0.5)
                    if self.template_match("reclamation/anchor_base")[0] >= 0.45:
                        break
                # 根据模式点对应的按钮
                mode_pos = {16: (1180, 500), 48: (1400, 500), 32: (666, 650)}
                tap_pos = mode_pos.get(mode)
                if not tap_pos:
                    raise Exception(f"未知的 RelaunchAnchor 模式：{mode}")
                self.tap(tap_pos, interval=1)
                # 等待基地入口消失（模式选中后页面切换）
                for _ in range(20):
                    if self.template_match("reclamation/anchor_base")[0] < 0.75:
                        break
                    self.sleep(0.5)
                self.sleep(0.5)
                self.tap((960, 590), interval=1)
                for _ in range(30):
                    if self.find("reclamation/anchor_startup", judge=False):
                        logger.info("生息演算导航完成（RelaunchAnchor）")
                        return
                    if self.find("reclamation/anchor_unlock", judge=False):
                        raise Exception("所选的 RelaunchAnchor 模式未解锁")
                    self.sleep(1)
                if attempt < 2:
                    logger.warning(f"RelaunchAnchor 导航第{attempt + 1}次失败，重试")
            raise Exception("无法找到指定的 RelaunchAnchor 模式")

    def waiting_solver(self, *, restart_on_timeout: bool = True, first_check=None):
        """等待当前场景变化；超时返回 False，可由调用方禁止重启。"""
        recognizer = self.recog
        previous = recognizer.__dict__.get("_scene_wait_restart_on_timeout")
        recognizer._scene_wait_restart_on_timeout = (
            restart_on_timeout and previous is not False
        )
        try:
            return self._wait_for_scene_change(restart_on_timeout, first_check)
        finally:
            if previous is None:
                recognizer.__dict__.pop("_scene_wait_restart_on_timeout", None)
            else:
                recognizer._scene_wait_restart_on_timeout = previous

    def _wait_for_scene_change(self, restart_on_timeout, first_check):
        self._observation_remaining()
        scene = self.scene()
        self._observation_remaining()
        if scene not in self.waiting_scene:
            return True
        wait_label = (
            "LOADING"
            if scene == Scene.STARTUP_LOADING
            else scene_list[str(scene)]["label"]
        )
        sleep_time, wait_count = getattr(config.conf.waiting_scene, wait_label)
        if (
            scene != Scene.CONNECTING
            or first_check is None
            or not 0 < first_check < sleep_time
        ):
            first_check = None
        run_allowance = 0
        if scene in (Scene.CONNECTING, Scene.LOADING):
            from arknights_mower.utils.run_order_network import (
                run_order_network_compensation,
            )

            run_allowance = min(
                run_order_network_compensation(self.recog, config.conf),
                MAX_COMPENSATION_SECONDS,
            )
        adaptive_wait = (
            getattr(config.conf, "waiting_scene_network_adaptive", False) is True
        )
        observe_network = (
            adaptive_wait
            or run_allowance > 0
            or (getattr(config.conf, "run_order_network_adaptive", False) is True)
        )
        if observe_network and scene in (Scene.CONNECTING, Scene.LOADING):
            if self._wait_for_network_scene(
                scene,
                sleep_time,
                wait_count,
                adaptive=adaptive_wait,
                run_allowance=run_allowance,
                first_check=first_check,
            ):
                return True
        else:
            self.recog.__dict__.pop("_network_wait_episode", None)
            for index in range(wait_count):
                interval = sleep_time
                if index == 0 and first_check is not None:
                    started = time.monotonic()
                    self.sleep(first_check)
                    if self.scene() != scene:
                        return True
                    elapsed = max(first_check, time.monotonic() - started)
                    interval = max(0, sleep_time - elapsed)
                self.sleep(interval)
                if self.scene() != scene:
                    return True
        remaining = self._observation_remaining()
        logger.warning("相同场景等待超时")
        if not restart_on_timeout:
            return False
        # 退出后需等三秒再确认游戏前台。剩余时间不足时不启动这次重进。
        restart_delay = 3
        if remaining is not None and remaining <= restart_delay:
            raise ObservationTimeout("剩余观察时间不足以重新进入游戏")
        claim_scene_restart()
        self.recog.__dict__.pop("_network_wait_episode", None)
        self.device.exit()
        if remaining is None:
            csleep(restart_delay)
        else:
            self.sleep(restart_delay)
        self.check_current_focus()
        return False

    def _network_wait_source(self, scene):
        if scene == Scene.CONNECTING:
            return "CONNECTING"
        return None

    def _wait_for_network_scene(
        self,
        scene,
        sleep_time,
        wait_count,
        *,
        adaptive,
        run_allowance,
        first_check=None,
    ):
        observations = get_network_adaptation(self.recog)
        started = time.monotonic()
        first_regular_check = started + sleep_time if first_check is not None else None
        label = scene_list[str(scene)]["label"]
        base_seconds = sleep_time * wait_count
        network_source = self._network_wait_source(scene)
        network_started = started
        network_base_seconds = base_seconds
        network_comment = scene_list[str(scene)]["comment"]
        protected = adaptive or run_allowance > 0
        episode = self.recog.__dict__.get("_network_wait_episode")
        if not protected or not isinstance(episode, NetworkWaitGuard):
            event = (
                observations.take_wait(label, datetime.now(), base_seconds=base_seconds)
                if adaptive
                else None
            )
            allowance = max(
                run_allowance, event.compensation_seconds if event is not None else 0
            )
            scene_budgets = {
                name: float(interval * count)
                for name in ADAPTIVE_WAIT_SCENES
                for interval, count in (getattr(config.conf.waiting_scene, name),)
            }
            episode = NetworkWaitGuard(
                started + sum(scene_budgets.values()) + allowance,
                scene_budgets,
                allowance,
            )
            if allowance > 0:
                logger.info(
                    "本次【%s】使用联网等待补偿，等待上限由%s秒延长至%s秒。",
                    scene_list[str(scene)]["comment"],
                    f"{base_seconds:g}",
                    f"{base_seconds + allowance:g}",
                )
            if protected:
                self.recog._network_wait_episode = episode
        previous_guard = self.recog.__dict__.get("_network_wait_guard")
        observation_deadline = self.__dict__.get("_observation_deadline", float("inf"))
        if protected:
            self.recog._network_wait_guard = episode

        def record(*, timed_out=False):
            if network_source is None:
                return
            elapsed = time.monotonic() - network_started
            event = observations.record(
                network_source,
                elapsed_seconds=elapsed,
                base_seconds=network_base_seconds,
                observed_at=datetime.now(),
                timed_out=timed_out,
            )
            if event is not None and (
                (
                    getattr(config.conf, "run_order_network_adaptive", False) is True
                    and config.conf.run_order_buffer_time > 0
                    and elapsed > config.conf.run_order_buffer_time / 2
                )
                or (adaptive and elapsed > network_base_seconds / 2)
                or timed_out
            ):
                seconds = f"{elapsed:.1f}".removesuffix(".0")
                if timed_out:
                    logger.debug(f"【{network_comment}】等待超时，已等待{seconds}秒。")
                else:
                    logger.debug(f"【{network_comment}】等待结束，耗时{seconds}秒。")

        try:
            while (
                remaining := min(
                    episode.deadline - time.monotonic(),
                    observation_deadline - time.monotonic(),
                    episode.scene_budgets[label] + episode.allowance_remaining,
                )
            ) > 0:
                sample_started = time.monotonic()
                try:
                    interval = sleep_time
                    if first_check is not None:
                        interval, first_check = first_check, None
                    elif first_regular_check is not None:
                        interval = max(0, first_regular_check - sample_started)
                        first_regular_check = None
                    self.sleep(min(interval, remaining))
                    current_scene = self.scene()
                finally:
                    elapsed = max(0, time.monotonic() - sample_started)
                    base_used = min(episode.scene_budgets[label], elapsed)
                    episode.scene_budgets[label] -= base_used
                    episode.allowance_remaining = max(
                        0, episode.allowance_remaining - (elapsed - base_used)
                    )
                current_source = self._network_wait_source(current_scene)
                if current_source != network_source:
                    record()
                    network_source = current_source
                    network_started = time.monotonic()
                    if current_source is not None:
                        network_label = scene_list[str(current_scene)]["label"]
                        interval, count = getattr(
                            config.conf.waiting_scene, network_label
                        )
                        network_base_seconds = interval * count
                        network_comment = scene_list[str(current_scene)]["comment"]
                if current_scene == scene:
                    continue
                if not protected or current_scene not in (
                    Scene.CONNECTING,
                    Scene.LOADING,
                ):
                    self.recog.__dict__.pop("_network_wait_episode", None)
                    return True
                scene = current_scene
                label = scene_list[str(scene)]["label"]
                sleep_time, wait_count = getattr(config.conf.waiting_scene, label)
                base_seconds = sleep_time * wait_count
            record(timed_out=True)
            return False
        except ObservationTimeout:
            record(timed_out=True)
            raise
        finally:
            if protected:
                if previous_guard is None:
                    self.recog.__dict__.pop("_network_wait_guard", None)
                else:
                    self.recog._network_wait_guard = previous_guard

    def wait_for_scene_stable(
        self,
        target_scene: Scene | None = None,
        max_checks: int = 10,
        interval: float = 0.3,
        timeout_seconds: float = 8.0,
        interval_seconds: float = 0.2,
        min_stable_frames: int = 3,
        diff_threshold: float = 0.012,
    ) -> bool:
        if target_scene is not None:
            for _ in range(max_checks):
                if (scene := self.scene()) == target_scene:
                    return True
                if scene in self.waiting_scene:
                    if not self.waiting_solver():
                        return False
                else:
                    self.sleep(interval)
            return False

        start = datetime.now()
        stable_frames = 0
        last_gray = None
        while (datetime.now() - start).total_seconds() < timeout_seconds:
            self.recog.update()
            if self.find("connecting"):
                stable_frames = 0
                self.sleep(interval_seconds)
                continue
            current_gray = cv2.resize(self.recog.gray, (480, 270))
            if last_gray is not None:
                diff = np.mean(cv2.absdiff(current_gray, last_gray)) / 255.0
                if diff <= diff_threshold:
                    stable_frames += 1
                else:
                    stable_frames = 0
            last_gray = current_gray
            if stable_frames >= min_stable_frames:
                return True
            self.sleep(interval_seconds)
        return False

    def tap_and_detect_page_move(self, pos, text="", record_step=True) -> bool:
        before_scene = self.scene()
        before_gray = cv2.resize(self.recog.gray, (320, 180))
        self.tap(pos, interval=0.2)
        if record_step and hasattr(self, "record_nav_step"):
            try:
                self.record_nav_step("tap", pos=pos, text=text)
            except Exception:
                pass
        self.wait_for_scene_stable(timeout_seconds=5, interval_seconds=0.2)
        after_scene = self.scene()
        after_gray = cv2.resize(self.recog.gray, (320, 180))
        diff_ratio = float(np.mean(cv2.absdiff(after_gray, before_gray)) / 255.0)
        moved = after_scene != before_scene or diff_ratio > 0.02
        logger.info(
            f"tap detect moved={moved} diff={diff_ratio:.4f} scene:{before_scene}->{after_scene}"
        )
        return moved
