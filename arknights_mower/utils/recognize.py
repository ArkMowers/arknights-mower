import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache, partial
from typing import List, Optional, Tuple

import cv2
import numpy as np

from arknights_mower.utils import config, vision_np
from arknights_mower.utils import typealias as tp
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.image import (
    bytes2img,
    cmatch,
    cropimg,
    img2bytes,
    loadres,
    thres2,
)
from arknights_mower.utils.log import logger, save_screenshot_frame
from arknights_mower.utils.matcher import Matcher, resource_template_features
from arknights_mower.utils.operation_timing import timed_step
from arknights_mower.utils.scene import Scene, SceneComment
from arknights_mower.utils.scene_recovery import claim_scene_restart
from arknights_mower.utils.selection_order import stationary_selection_confirm
from arknights_mower.utils.staffing_overview import overview_tab
from arknights_mower.utils.vector import va


class RecognizeError(Exception):
    pass


@lru_cache(maxsize=1)
def _terminal_half_template(shape, pixels):
    """取所有像素对齐方式共有的完整 2×2 块，检查缩图能否排除原图匹配。"""
    height, width = shape
    rows, cols = (height - 1) // 2, (width - 1) // 2
    template = np.frombuffer(pixels, dtype=np.uint8).reshape(shape)
    centered = template - template.mean()
    length = np.linalg.norm(centered)
    if not rows or not cols or not length:
        return None

    # 每块的单位向量有四个 1/2，投影系数为块均值的两倍。页签起点横纵各有两种奇偶性。
    blocks = []
    for y in (0, 1):
        for x in (0, 1):
            part = centered[y : y + 2 * rows, x : x + 2 * cols]
            blocks.append(part.reshape(rows, 2, cols, 2).mean(axis=(1, 3)) * 2)
    proxy = np.mean(blocks, axis=0)
    proxy -= proxy.mean()
    norm = np.linalg.norm(proxy)
    if not norm:
        return None
    proxy /= norm
    if any(np.sum(block * proxy) < 0.9 * length for block in blocks):
        return None
    return proxy.astype(np.float32)


def _terminal_tab_possible(gray, template):
    if gray.shape != (1080, 1920):
        return True
    proxy = _terminal_half_template(template.shape, template.tobytes())
    if proxy is None:
        return True
    # 原图匹配与缩图模板在原图上的展开都与原模板相关至少 0.9，二者相关
    # 至少 cos(2 * acos(0.9)) = 0.62。块平均并去均值只会缩短图块向量。
    # 用浮点保留块均值，另留 0.02 余量。缩图只排除，不给出坐标或确认命中。
    reduced = cv2.resize(
        gray.astype(np.float32), (960, 540), interpolation=cv2.INTER_AREA
    )
    scores = cv2.matchTemplate(reduced, proxy, cv2.TM_CCOEFF_NORMED)
    return cv2.minMaxLoc(scores)[1] >= 0.60


@lru_cache(maxsize=1)
def _access_record_video_title(shape, pixels):
    """视频画面归一化后的标题比标准截图中的标题小。"""
    height, width = shape
    template = np.frombuffer(pixels, dtype=np.uint8).reshape(shape)
    return cv2.resize(
        template,
        (round(width * 0.85), round(height * 0.95)),
        interpolation=cv2.INTER_NEAREST,
    )


def captcha_panel_scope(gray: tp.GrayImage) -> tp.Scope | None:
    """白色面板须容纳现有验证码裁剪范围，零散亮点不能提供面板范围。"""
    ys, xs = np.nonzero(gray == 255)
    if not ys.size:
        return None
    x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())
    height, width = y1 - y0, x1 - x0
    if (
        int(height * 0.0056) < 1
        or width < int(height * 0.94)
        or ys.size < width * height * 0.1
    ):
        return None
    return (x0, y0), (x1, y1)


@dataclass
class NetworkWaitGuard:
    deadline: float
    scene_budgets: dict[str, float] = field(default_factory=dict)
    allowance_remaining: float = 0


# 已警告过尺寸不符的颜色匹配模板；元素来自 find 中固定的模板名，数量有上限。
_mismatched_templates: set[str] = set()

# 场景识别日志的静默期（秒）：同一场景在静默期内重复识别只记 DEBUG，
# 场景变化或超过静默期才记 INFO，避免重复场景占满实时日志。
SCENE_LOG_QUIET_PERIOD = 60.0


class Recognizer:
    def __init__(self, device: Device, screencap: bytes = None) -> None:
        self.device = device
        self.w = 1920
        self.h = 1080
        if screencap is None:
            self.clear()
        else:
            self.start(screencap)
            self._matcher = None
            self.scene = Scene.UNDEFINED
        self.loading_time = 0
        self.LOADING_TIME_LIMIT = 5
        self.last_scene = None
        self.last_scene_time = datetime.now()

    def clear(self):
        self.release_frame()
        self.scene = Scene.UNDEFINED

    def release_frame(self):
        """释放标准画面帧、采集时间和匹配结果，保留场景停留计时。"""
        self.capture_started_at = None
        self._screencap = None
        self._img = None
        self._gray = None
        self._matcher = None

    @property
    def screencap(self):
        """Encode only explicit byte requests, retaining the current observation."""
        if self._img is None:
            self.start()
        if self._screencap is None:
            self._screencap = bytes(img2bytes(self._img))
        return self._screencap

    @property
    def img(self):
        if self._img is None:
            self.start()
        return self._img

    @property
    def gray(self):
        if self._gray is None:
            self.start()
        return self._gray

    @property
    def matcher(self):
        if self._matcher is None:
            self._matcher = Matcher(self.gray)
        return self._matcher

    @timed_step("capture")
    def start(self, screencap: Optional[bytes] = None) -> None:
        """init with screencap"""
        retry_times = config.MAX_RETRYTIME
        while retry_times > 0:
            try:
                if screencap is not None:
                    self._install_frame(
                        (screencap, bytes2img(screencap), bytes2img(screencap, True))
                    )
                else:
                    self.check_current_focus()
                    legacy_requested_at = datetime.now()
                    self._install_frame(self.device.screencap(), legacy_requested_at)
                return
            except cv2.error as e:
                logger.warning(e)
                retry_times -= 1
                time.sleep(1)
                continue
        raise RuntimeError("init Recognizer failed")

    def update(self) -> None:
        if config.stop_mower.is_set():
            raise MowerExit
        self.clear()

    def set_frame(self, frame) -> None:
        """安装本次手势按住期间的截图，后续输入仍照常清空缓存。"""
        self.update()
        self._install_frame(frame)

    def _install_frame(self, frame, legacy_requested_at=None):
        self._screencap, self._img, self._gray = frame
        self.capture_started_at = getattr(frame, "requested_at", legacy_requested_at)

    def reset_after_external_control(self) -> None:
        """重新开始连续观测时，丢弃旧标准画面帧及场景停留计时。"""
        self.__dict__.pop("_network_wait_episode", None)
        self.update()
        self.last_scene = None
        self.last_scene_time = datetime.now()
        self.loading_time = 0

    def color(self, x: int, y: int) -> tp.Pixel:
        """get the color of the pixel"""
        return self.img[y][x]

    def save_screencap(self, folder):
        # del folder  # 兼容2024.05旧版接口
        save_screenshot_frame(self.img, folder)

    def detect_index_scene(self) -> bool:
        res = loadres("index_nav", True)
        h, w = res.shape
        img = cropimg(self.gray, ((25, 17), (25 + w, 17 + h)))
        img = thres2(img, 250)
        result = cv2.matchTemplate(img, res, cv2.TM_SQDIFF_NORMED)
        result = result[0][0]
        logger.debug(result)
        return result < 0.31

    def _is_terminal_main(self) -> bool:
        """七页签终端主页优先在左下角确认，其他布局继续全屏查找。"""
        template = loadres("terminal_main", True)
        height, width = template.shape
        x, y = 90, 959
        tab = self.gray[y : y + height, x : x + width]
        if tab.shape == template.shape:
            score = cv2.matchTemplate(tab, template, cv2.TM_CCOEFF_NORMED)[0, 0]
            if score >= 0.98:
                return True
        return _terminal_tab_possible(self.gray, template) and bool(
            self.find("terminal_main")
        )

    def check_current_focus(self) -> bool:
        if self.device.check_current_focus():
            probe = getattr(self.device, "check_ui_responsive", None)
            if probe is not None:
                probe()
            self.reset_after_external_control()
            return True
        return False

    def check_loading_time(self):
        if self._scene_wait_is_managed():
            return
        if self.scene == Scene.CONNECTING:
            self.loading_time += 1
            if self.loading_time > 1:
                logger.debug(f"检测到连续等待{self.loading_time}次")
        else:
            self.loading_time = 0
        if self.loading_time > self.LOADING_TIME_LIMIT:
            logger.info(f"检测到连续等待{self.loading_time}次")
            self.device.exit()
            time.sleep(3)
            self.check_current_focus()

    def check_announcement(self):
        img = cropimg(self.gray, ((960, 0), (1920, 540)))
        tpl = loadres("announcement_close", True)
        msk = thres2(tpl, 1)
        result = cv2.matchTemplate(img, tpl, cv2.TM_SQDIFF_NORMED, None, msk)
        min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
        if min_val < 0.02:
            return (min_loc[0] + 960 + 42, min_loc[1] + 42)

    def _scene_wait_is_managed(self):
        restart_on_timeout = self.__dict__.get("_scene_wait_restart_on_timeout")
        if self.scene not in (Scene.CONNECTING, Scene.LOADING):
            self.__dict__.pop("_network_wait_episode", None)
            return (
                self.scene == Scene.STARTUP_LOADING and restart_on_timeout is not None
            )
        return restart_on_timeout is False or isinstance(
            getattr(self, "_network_wait_guard", None), NetworkWaitGuard
        )

    def check_freeze(self, current_time):
        # 等待函数按同一截止时间决定是否重启，此处不提前关闭游戏。
        if self._scene_wait_is_managed():
            self.last_scene = self.scene
            self.last_scene_time = current_time
            return
        if self.scene != self.last_scene:
            self.last_scene_time = current_time
            self.last_scene = self.scene
        else:
            elapsed_time = (current_time - self.last_scene_time).total_seconds()
            if elapsed_time > config.conf.run_order_delay * 90:
                logger.warning("相同场景等待超时 ")
                probe = getattr(self.device, "check_ui_responsive", None)
                if probe is not None:
                    probe()
                claim_scene_restart()
                self.last_scene = None
                self.last_scene_time = current_time
                self.device.exit()
                # 退出后旧场景已失效，导航必须重新获取画面。
                self.clear()

    def _log_scene(self, message: str) -> None:
        """记录场景识别结果；静默期从上次按 INFO 报告该场景时算起。"""
        now = time.monotonic()
        if (
            getattr(self, "_logged_scene", None) == self.scene
            and now - self._logged_scene_at < SCENE_LOG_QUIET_PERIOD
        ):
            # stacklevel 让 runtime.log 仍记录识别函数名和行号。
            logger.debug(message, stacklevel=2)
            return
        self._logged_scene = self.scene
        self._logged_scene_at = now
        logger.info(message, stacklevel=2)

    def get_scene(self) -> int:
        """复用当前帧的场景，首次识别时按优先级匹配。"""
        current_time = datetime.now()
        # 检查模拟器是否卡死，超过跑单时间*90秒则视为卡死
        if self.scene != Scene.UNDEFINED:
            self.check_freeze(current_time)
            return self.scene

        matched = _first_scene(self, _SCENE_RULES)
        if matched is not None:
            self.scene = matched
        else:
            self.scene = Scene.UNKNOWN
            self.check_current_focus()

        self._log_scene(f"Scene {self.scene}: {SceneComment[self.scene]}")
        self.check_freeze(current_time)
        return self.scene

    def find_ra_battle_exit(self) -> tp.Scope | None:
        score, scope = self.template_match(
            "ra/battle_exit", ((75, 47), (165, 126)), cv2.TM_CCOEFF_NORMED
        )
        return scope if score > 0.8 else None

    def detect_ra_adventure(self) -> bool:
        img = cropimg(self.gray, ((385, 365), (475, 465)))
        img = thres2(img, 250)
        res = loadres("ra/adventure", True)
        result = cv2.matchTemplate(img, res, cv2.TM_CCOEFF_NORMED)
        min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
        logger.debug(f"{max_val=} {max_loc=}")
        return max_val >= 0.9

    def get_ra_scene(self) -> int:
        """
        生息演算场景识别
        """
        # 场景缓存
        if self.scene != Scene.UNDEFINED:
            return self.scene

        # 连接中，优先级最高
        if self.find("connecting"):
            self.scene = Scene.CONNECTING
        elif self.find("loading"):
            self.scene = Scene.UNKNOWN
        elif self.find("loading4"):
            self.scene = Scene.UNKNOWN

        # 奇遇
        elif self.detect_ra_adventure():
            self.scene = Scene.RA_ADVENTURE

        # 快速跳过剧情对话
        elif self.find("ra/guide_dialog"):
            self.scene = Scene.RA_GUIDE_DIALOG

        # 快速退出作战
        elif self.find_ra_battle_exit():
            self.scene = Scene.RA_BATTLE
        elif self.find("ra/battle_exit_dialog"):
            self.scene = Scene.RA_BATTLE_EXIT_CONFIRM

        # 作战与分队
        elif self.find("ra/squad_edit"):
            self.scene = Scene.RA_SQUAD_EDIT
        elif self.find("ra/start_action"):
            if self.find("ra/action_points"):
                self.scene = Scene.RA_BATTLE_ENTRANCE
            else:
                self.scene = Scene.RA_GUIDE_BATTLE_ENTRANCE
        elif self.find("ra/get_item"):
            self.scene = Scene.RA_GET_ITEM
        elif self.find("ra/return_from_kitchen"):
            self.scene = Scene.RA_KITCHEN
        elif self.find("ra/squad_edit_confirm_dialog"):
            self.scene = Scene.RA_SQUAD_EDIT_DIALOG
        elif self.find("ra/enter_battle_confirm_dialog"):
            self.scene = Scene.RA_SQUAD_ABNORMAL
        elif self.find("ra/battle_complete"):
            self.scene = Scene.RA_BATTLE_COMPLETE

        # 结算界面
        elif self.find("ra/day_complete"):
            self.scene = Scene.RA_DAY_COMPLETE
        elif self.find("ra/period_complete") and self.find("ra/click_anywhere"):
            self.scene = Scene.RA_PERIOD_COMPLETE

        # 森蚺图耶对话
        elif self.find("ra/guide_entrance"):
            self.scene = Scene.RA_GUIDE_ENTRANCE

        # 存档操作
        elif self.find("ra/delete_save_confirm_dialog"):
            self.scene = Scene.RA_DELETE_SAVE_DIALOG

        # 地图识别
        elif self.find("ra/waste_time_button"):
            self.scene = Scene.RA_DAY_DETAIL
        elif self.find("ra/waste_time_dialog"):
            self.scene = Scene.RA_WASTE_TIME_DIALOG
        elif self.find("ra/map_back", thres=200) and self.color(1817, 333)[0] > 250:
            self.scene = Scene.RA_MAP

        # 一张便条
        elif self.find("ra/notice"):
            self.scene = Scene.RA_NOTICE

        # 一张便条
        elif self.find("ra/no_enough_drink"):
            self.scene = Scene.RA_INSUFFICIENT_DRINK

        # 从首页选择终端进入生息演算主页
        elif self.find("terminal_longterm"):
            self.scene = Scene.TERMINAL_LONGTERM
        elif self.find("ra/main_title"):
            self.scene = Scene.RA_MAIN
        elif self.detect_index_scene():
            self.scene = Scene.INDEX
        elif self._is_terminal_main():
            self.scene = Scene.TERMINAL_MAIN
        else:
            self.scene = Scene.UNKNOWN
            self.check_current_focus()

        log_msg = f"Scene: {self.scene}: {SceneComment[self.scene]}"
        if self.scene == Scene.UNKNOWN:
            logger.debug(log_msg)
        else:
            self._log_scene(log_msg)

        self.check_loading_time()

        return self.scene

    def get_sf_scene(self) -> int:
        """
        隐秘战线场景识别
        """
        # 场景缓存
        if self.scene != Scene.UNDEFINED:
            return self.scene

        # 连接中，优先级最高
        if self.find("connecting"):
            self.scene = Scene.CONNECTING

        elif self.find("sf/success") or self.find("sf/failure"):
            self.scene = Scene.SF_RESULT
        elif self.find("sf/continue"):
            self.scene = Scene.SF_CONTINUE
        elif self.find("sf/select"):
            self.scene = Scene.SF_SELECT
        elif self.find("sf/properties"):
            self.scene = Scene.SF_ACTIONS
        elif self.find("sf/continue_event"):
            self.scene = Scene.SF_EVENT
        elif self.find("sf/team_pass"):
            self.scene = Scene.SF_TEAM_PASS

        elif self.find("sf/inheritance", scope=((1490, 0), (1920, 100))):
            self.scene = Scene.SF_SELECT_TEAM

        # 从首页进入隐秘战线
        elif self.detect_index_scene():
            self.scene = Scene.INDEX
        elif self._is_terminal_main():
            self.scene = Scene.TERMINAL_MAIN
        elif self.find("main_theme"):
            self.scene = Scene.TERMINAL_MAIN_THEME
        elif self.find("sf/entrance"):
            self.scene = Scene.SF_ENTRANCE
        elif self.find("sf/info"):
            self.scene = Scene.SF_INFO

        elif self.find("sf/click_anywhere"):
            self.scene = Scene.SF_CLICK_ANYWHERE
        elif self.find("sf/end"):
            self.scene = Scene.SF_END
        elif self.find("sf/exit"):
            self.scene = Scene.SF_EXIT

        else:
            self.scene = Scene.UNKNOWN
            self.check_current_focus()

        log_msg = f"Scene: {self.scene}: {SceneComment[self.scene]}"
        if self.scene == Scene.UNKNOWN:
            logger.debug(log_msg)
        else:
            self._log_scene(log_msg)

        self.check_loading_time()

        return self.scene

    def get_sss_scene(self) -> int:
        """
        保全导航场景识别
        """
        # 场景缓存
        if self.scene != Scene.UNDEFINED:
            return self.scene

        # 连接中，优先级最高
        if self.find("connecting"):
            self.scene = Scene.CONNECTING

        elif self.detect_index_scene():
            self.scene = Scene.INDEX
        elif self._is_terminal_main():
            self.scene = Scene.TERMINAL_MAIN
        elif self.find("terminal_regular"):
            self.scene = Scene.TERMINAL_REGULAR
        elif self.find("sss/deploy_button"):
            self.scene = Scene.SSS_DEPLOY
        elif self.find("sss/redeploy_button"):
            self.scene = Scene.SSS_REDEPLOY
        elif self.find("sss/main"):
            self.scene = Scene.SSS_MAIN
        elif self.find("sss/start_button"):
            self.scene = Scene.SSS_START
        elif self.find("sss/ec_button"):
            self.scene = Scene.SSS_EC
        elif self.find("sss/device_button") or self.find("sss/next_step_button"):
            self.scene = Scene.SSS_DEVICE
        elif self.find("sss/squad_button"):
            self.scene = Scene.SSS_SQUAD
        elif self.find("sss/action_preparation"):
            self.scene = Scene.SSS_DEPLOY
        elif self.find("sss/confirm"):
            self.scene = Scene.SSS_CONFIRM
        elif self.find("sss/loading"):
            self.scene = Scene.SSS_LOADING
        elif self.find("sss/close_button"):
            self.scene = Scene.SSS_GUIDE
        else:
            self.scene = Scene.UNKNOWN
            self.check_current_focus()

        logger.info(f"Scene: {self.scene}: {SceneComment[self.scene]}")

        self.check_loading_time()

        return self.scene

    def get_train_scene(self) -> int:
        """
        训练室场景识别
        """
        # 场景缓存
        if self.scene != Scene.UNDEFINED:
            return self.scene
        # 连接中，优先级最高
        if self.find("connecting"):
            self.scene = Scene.CONNECTING
        elif self.find("arrange_check_in_on") or self.find("room_detail"):
            # 进驻详情浮窗（浮窗头 room_detail 或浮窗上的关闭按钮 arrange_check_in_on）：
            # 浮窗开着时优先识别为详情浮层，须在 train_main/training_support 之前（否则
            # 浮窗被误标 217/219）；不能用 arrange_check_in（裸主页面也有，加了会恒 205）。
            # 205 是基建放大视角，back() 会退到基建主界面而非训练室主界面，关浮窗应点
            # arrange_check_in_on（见 _close_room_detail）。
            self.scene = Scene.INFRA_DETAILS
        elif self.find("train_main"):
            self.scene = Scene.TRAIN_MAIN
        elif self.find("skill_collect_confirm"):
            self.scene = Scene.TRAIN_FINISH
        elif self.find("training_support"):
            self.scene = Scene.TRAIN_SKILL_SELECT
        elif self.find("upgrade_failure"):
            self.scene = Scene.TRAIN_SKILL_UPGRADE_ERROR
        elif self.find("skill_confirm"):
            self.scene = Scene.TRAIN_SKILL_UPGRADE
        elif self.find("infra_overview"):
            self.scene = Scene.INFRA_MAIN
        else:
            self.scene = Scene.UNKNOWN
            self.check_current_focus()

        logger.info(f"Scene: {self.scene}: {SceneComment[self.scene]}")

        self.check_loading_time()

        return self.scene

    def get_factory_scene(self) -> int:
        """
        加工站场景
        """
        if self.scene != Scene.UNDEFINED:
            return self.scene
        # 连接中，优先级最高
        if self.find("connecting"):
            self.scene = Scene.CONNECTING
        elif self.find("order_label"):
            # 已离开连接画面，清除加工站的连续等待计数。
            self.loading_time = 0
            # 订单标题在弹窗后仍可能可见，沿用通用场景的识别顺序。
            return self.get_scene()
        elif (matched := _first_scene(self, _FACTORY_RULES)) is not None:
            self.scene = matched
        elif self.find("infra_overview"):
            self.scene = Scene.INFRA_MAIN
        else:
            self.scene = Scene.UNKNOWN
            self.check_current_focus()

        logger.info(f"Scene: {self.scene}: {SceneComment[self.scene]}")

        self.check_loading_time()

        return self.scene

    def is_black(self) -> None:
        """check if the current scene is all black"""
        return np.max(self.gray[:, 105:-105]) < 16

    def find_clue_access_record(self):
        """在固定区域比较完整标题字形，不读取文字或比较背景纹理。"""
        red, green, blue = cv2.split(self.img[250:365, 800:1120])
        darkest = cv2.min(cv2.min(red, green), blue)
        brightest = cv2.max(cv2.max(red, green), blue)
        foreground = cv2.bitwise_and(
            cv2.inRange(darkest, 190, 255),
            cv2.inRange(cv2.subtract(brightest, darkest), 0, 40),
        )
        if cv2.countNonZero(foreground) == 0:
            return None

        template = loadres("clue/access_record_title", True)
        video_title = _access_record_video_title(template.shape, template.tobytes())
        for reference in (template, video_title):
            result = cv2.matchTemplate(foreground, reference, cv2.TM_CCOEFF_NORMED)
            _, score, _, (x, y) = cv2.minMaxLoc(result)
            if score >= 0.68:
                return (
                    (800 + x, 250 + y),
                    (800 + x + reference.shape[1], 250 + y + reference.shape[0]),
                )
        return None

    def find(
        self,
        res: tp.Res,
        draw: bool = False,
        scope: tp.Scope | None = None,
        thres: int | None = None,
        judge: bool = True,
        strict: bool = False,
        threshold: float = 0.0,
        score: float | None = None,
    ) -> tp.Scope:
        """
        查找元素是否出现在画面中

        :param res: 待识别元素资源文件名
        :param draw: 是否将识别结果输出到屏幕
        :param scope: ((x0, y0), (x1, y1))，提前限定元素可能出现的范围
        :param thres: 是否在匹配前对图像进行二值化处理
        :param judge: 是否加入更加精确的判断
        :param strict: 是否启用严格模式，未找到时报错
        :param score: 是否启用分数限制，有些图片精确识别需要提高分数阈值

        :return ret: 若匹配成功，则返回元素在游戏界面中出现的位置，否则返回 None
        """
        if score is not None:
            threshold = score
        if res == "clue/access_record":
            return self.find_clue_access_record()
        normalized_res = str(res).replace("\\", "/")
        force_feature_match = "navigation/stage/" in normalized_res

        color = {
            "1800": (163, 980),
            "12cadpa": (1810, 21),
            "arrange_confirm": (963, 969),
            "arrange_order_options": (1652, 23),
            ## "arrange_order_options_scene": (369, 199),
            "clue": (1656, 940),
            "clue/daily": (526, 623),
            "clue/filter_all": (1297, 99),
            "clue/give_away": (25, 18),
            "clue/receive": (1295, 15),
            "clue/summary": (59, 153),
            "confirm": (0, 683),
            "control_central_assistants": (39, 560),
            "credit_shop_countdown": (1511, 1017),
            "depot": (1575, 980),
            "double_confirm/exit": (940, 464),
            "double_confirm/friend": (978, 465),
            "double_confirm/give_up": (574, 716),
            "double_confirm/infrastructure": (1077, 435),
            "double_confirm/login_cancelled": (780, 460),
            "double_confirm/main": (835, 683),
            "double_confirm/network": (708, 435),
            "double_confirm/recruit": (981, 464),
            "double_confirm/retry_login": (1164, 712),
            "double_confirm/voice": (745, 435),
            "drone": (274, 437),
            "factory_collect": (1542, 886),
            "fight/refresh": (1639, 22),
            "hypergryph": (0, 961),
            # "infra_overview": (54, 135),
            "infra_overview_in": (64, 705),
            # "infra_todo": (13, 1013),
            "loading2": (630, 240),
            "login_account": (622, 703),
            # "login_awake": (888, 743),
            "login_connecting": (760, 881),
            "login_loading": (920, 388),
            "login_logo": (601, 332),
            "read_mail": (1541, 947),
            "nav_bar": (655, 0),
            "nav_button": (26, 20),
            "navigation/collection/AP-1": (203, 821),
            "navigation/collection/CA-1": (203, 821),
            "navigation/collection/CE-1": (243, 822),
            "navigation/collection/LS-1": (240, 822),
            "navigation/collection/SK-1": (204, 821),
            "navigation/collection/PR-A-1": (550, 629),
            "navigation/collection/PR-B-1": (496, 629),
            "navigation/collection/PR-C-1": (487, 586),
            "navigation/collection/PR-D-1": (516, 619),
            "navigation/ope_hard_small": (819, 937),
            "navigation/ope_normal_small": (494, 930),
            "navigation/record_restoration": (274, 970),
            "next_step": (915, 811),
            "ope_agency_lock": [(1565, 856), (1565, 875)],
            "ope_elimi_agency_confirm": (1554, 941),
            # "ope_elimi_agency_panel": (1409, 612),
            "ope_eliminate": (1332, 938),
            "ope_recover_originite_on": (1514, 124),
            "ope_recover_potion_on": (1046, 127),
            "ope_select_start": (1579, 701),
            "operation/x3": (1477, 601),
            "operation/x4": (1478, 509),
            "open_recruitment": (192, 143),
            "pull_once": (1260, 950),
            "read_and_agree": (1115, 767),
            "recruiting_instructions": (343, 179),
            "riic/exp": (1385, 239),
            "riic/manufacture": (1328, 126),
            "riic/report_title": (1712, 25),
            "spent_credit": (332, 264),
            "shop_cart": (1252, 842),
            "shop_credit_2": (1657, 135),
            "skip": (1803, 32),
            # "terminal_main": (113, 959),
            "terminal_pre2": (1459, 797),
        }

        template_matching_score = {
            "connecting": 0.7,
            "navigation/ope_hard": 0.7,
            "navigation/ope_hard_small": 0.7,
            "navigation/ope_normal": 0.7,
            "navigation/ope_normal_small": 0.7,
            "operation/x3": 0.8,
            "operation/x4": 0.8,
            "recruit/agent_token": 0.8,
            "recruit/agent_token_first": 0.8,
            "recruit/lmb": 0.7,
            "recruit/riic_res/CASTER": 0.7,
            "recruit/riic_res/MEDIC": 0.7,
            "recruit/riic_res/PIONEER": 0.7,
            "recruit/riic_res/SPECIAL": 0.7,
            "recruit/riic_res/SNIPER": 0.7,
            "recruit/riic_res/SUPPORT": 0.7,
            "recruit/riic_res/TANK": 0.7,
            "recruit/riic_res/WARRIOR": 0.7,
            "recruit/time": 0.8,
            "recruit/stone": 0.7,
        }

        if not force_feature_match and res in color:
            templates = [(res, loadres("depot_vault" if res == "depot" else res))]
            if res == "clue":
                # 灰色按钮替换旧图标，橙色按钮复用已有模板；均避开数量角标。
                templates.append(("clue/fast_place", loadres("clue/fast_place")))
            for name, res_img in templates:
                h, w, _ = res_img.shape

                pos_list = color[res]
                if not isinstance(pos_list[0], tuple):
                    pos_list = [color[res]]
                if res == "hypergryph":
                    # 登录页厂商标识可能有像素级位置差异；先匹配原位置，再搜索邻域。
                    x, y = pos_list[0]
                    frame_h, frame_w = self.img.shape[:2]
                    pos_list += [
                        (x + dx, y + dy)
                        for dy in range(-2, 3)
                        for dx in range(-2, 3)
                        if (dx or dy)
                        and 0 <= x + dx <= frame_w - w
                        and 0 <= y + dy <= frame_h - h
                    ]
                for pos in pos_list:
                    scope = pos, va(pos, (w, h))
                    img = cropimg(self.img, scope)
                    # 画面边缘会截断裁剪区域，尺寸不符时 ssim 无法比较，按未找到处理。
                    if img.shape != res_img.shape:
                        if name not in _mismatched_templates:
                            _mismatched_templates.add(name)
                            logger.warning(
                                f"颜色匹配模板 {name} 的识别位置超出画面：裁剪为 "
                                f"{img.shape[1]}×{img.shape[0]}，模板为 {w}×{h}，按未找到处理"
                            )
                        continue
                    if cmatch(img, res_img, draw=draw):
                        gray = cropimg(self.gray, scope)
                        gray_res_img = cv2.cvtColor(res_img, cv2.COLOR_RGB2GRAY)
                        ssim = vision_np.ssim(gray, gray_res_img)
                        threshold = 0.9
                        if res in template_matching_score:
                            threshold = template_matching_score[res]
                        if ssim >= threshold:
                            logger.debug(f"find: {res} {scope=} {ssim=}")
                            return scope

            if res == "confirm":
                # 背景透出会改变整条按钮栏的颜色/纹理；保留原匹配，失败时
                # 只复核固定位置的完整勾选图标，不扩大搜索区域或降低阈值。
                return self.find_confirm_button()
            return None

        template_matching = {
            # 空槽有固定图标；头像特征误匹配不能确认空槽或清除实际驻员。
            "infra_no_operator": scope or ((0, 0), (1920, 1080)),
            "sss/main": ((1450, 180), (1920, 370)),
            "sss/action_preparation": (1080, 652),
            "sss/deploy_button": ((1450, 850), (1920, 1080)),
            "sss/redeploy_button": ((1450, 850), (1920, 1080)),
            "sss/device_button": ((1450, 850), (1920, 1080)),
            "sss/next_step_button": ((1450, 850), (1920, 1080)),
            "recycle/dashboard": ((465, 148), (682, 264)),
            "infra_collect_factory": ((240, 980), (1920, 1080)),
            "infra_collect_recycle": ((240, 980), (1920, 1080)),
            # "arrange_check_in": ((30, 300), (175, 700)),
            "terminal_main": ((0, 0), (1920, 1080)),
            "arrange_check_in_on": ((30, 300), (175, 700)),
            "biography": (768, 934),
            "business_card": (55, 165),
            "collection": ((560, 940), (1200, 1080)),
            "collection_small": (1053, 982),
            "connecting": (1087, 978),
            "episode": (535, 937),
            "fight/use": (858, 864),
            "friend_list": (61, 306),
            "credit_visiting": (78, 220),
            "manufacture_product_cancel_confirm": ((500, 430), (1420, 540)),
            "manufacture_product_select": ((1150, 15), (1900, 110)),
            "manufacture_product_change_confirm": ((1190, 750), (1510, 840)),
            "trade_strategy_select": ((590, 850), (1330, 970)),
            "order_label": (404, 137),
            "clue_next_black": ((1600, 850), (1920, 1030)),
            # 会客室信息板页面：底栏「访问人次」固定在左下角
            "clue/message_board_page": ((0, 960), (540, 1080)),
            "loading": (736, 333),
            "loading2": (630, 240),
            "loading3": (1681, 1000),
            "loading4": (828, 429),
            # 启动画面的健康提示随 Logo 淡入淡出，按固定位置匹配文字形状。
            "loading7": (106, 635),
            "startup_publisher_logo": ((682, 384), (931, 503)),
            "startup_title_banner": ((762, 701), (1158, 745)),
            "main_theme": ((250, 940), (570, 1080)),
            "main_theme_small": (321, 973),
            "materiel_ico": (892, 61),
            "skill_collect_confirm": (1160, 835),
            "mission_daily": ((600, 0), (1920, 140)),
            "mission_trainee_on": ((685, 15), (1910, 100)),
            "mission_weekly": ((600, 0), (1920, 140)),
            "mission_daily_on": ((685, 15), (1910, 100)),
            "mission_weekly_on": ((685, 15), (1910, 100)),
            "navigation/collection/AP_entry": ((0, 170), (1920, 870)),
            "navigation/collection/CA_entry": ((0, 170), (1920, 870)),
            "navigation/collection/CE_entry": ((0, 170), (1920, 870)),
            "navigation/collection/LS_entry": ((0, 170), (1920, 870)),
            "navigation/collection/SK_entry": ((0, 170), (1920, 870)),
            "navigation/collection/PR-A_entry": ((0, 170), (1920, 870)),
            "navigation/collection/PR-B_entry": ((0, 170), (1920, 870)),
            "navigation/collection/PR-C_entry": ((0, 170), (1920, 870)),
            "navigation/collection/PR-D_entry": ((0, 170), (1920, 870)),
            "navigation/episode": (1560, 944),
            "navigation/ope_difficulty": [(0, 920), (120, 1080)],
            "navigation/ope_normal": (172, 950),
            "navigation/ope_normal_small": (494, 930),
            "navigation/ope_hard": (172, 950),
            "navigation/ope_hard_small": (819, 937),
            "ope_agency_going": ((508, 941), (715, 1021)),
            "ope_agency_fail": (809, 959),
            "ope_failed": (183, 465),
            "ope_finish": (87, 265),
            "ope_plan": (1278, 24),
            "ope_select_start_empty": ((0, 0), (400, 400)),
            "recruit/agent_token": ((1740, 765), (1920, 805)),
            "recruit/agent_token_first": ((1700, 760), (1920, 810)),
            "recruit/available_level": (1294, 234),
            "recruit/begin_recruit": scope,
            "recruit/career_needs": (350, 593),
            "recruit/lmb": (945, 27),
            "recruit/recruit_done": scope,
            "recruit/recruit_lock": scope,
            "recruit/job_requirements": scope,
            "recruit/ticket": ((900, 0), (1920, 120)),
            "recruit/time": (1304, 112),
            "recruit/refresh": (1366, 560),
            "recruit/refresh_comfirm": (1237, 714),
            "recruit/riic_res/CASTER": ((750, 730), (1920, 860)),
            "recruit/riic_res/MEDIC": ((750, 730), (1920, 860)),
            "recruit/riic_res/PIONEER": ((750, 730), (1920, 860)),
            "recruit/riic_res/SPECIAL": ((750, 730), (1920, 860)),
            "recruit/riic_res/SNIPER": ((750, 730), (1920, 860)),
            "recruit/riic_res/SUPPORT": ((750, 730), (1920, 860)),
            "recruit/riic_res/TANK": ((750, 730), (1920, 860)),
            "recruit/riic_res/WARRIOR": ((750, 730), (1920, 860)),
            "recruit/start_recruit": (1438, 849),
            "recruit/stone": ((900, 0), (1920, 120)),
            "riic/assistants": ((1320, 400), (1600, 650)),
            "riic/iron": ((1570, 230), (1630, 340)),
            "riic/orundum": ((1500, 320), (1800, 550)),
            "riic/trade": ((1320, 250), (1600, 500)),
            "upgrade": (997, 501),
            # 未选中干员时详情栏收起，技能页签比选中态上移约 4px。
            # 留小范围容差，避免实际仍在选人页却被判未知并反复退出。
            "op_select_1": ((90, 464), (470, 555)),
            "op_select_2": ((90, 464), (470, 555)),
        }

        if not force_feature_match and res in template_matching:
            threshold = 0.9
            if res in template_matching_score:
                threshold = template_matching_score[res]

            pos = template_matching[res]
            res_name = res
            res = loadres(res, True)
            h, w = res.shape

            if isinstance(pos[0], tuple):
                scope = pos
            else:
                scope = pos, va(pos, (w, h))

            img = cropimg(self.gray, scope)
            result = cv2.matchTemplate(img, res, cv2.TM_CCOEFF_NORMED)
            min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)
            top_left = va(max_loc, scope[0])
            if max_val >= threshold:
                if res_name == "infra_collect_factory":
                    # 灰度图标相似时还需确认蓝色收取角标，取数量左侧的纯色区域。
                    x, y = top_left
                    badge = self.img[y + 4 : y + 14, x + 49 : x + 55]
                    red, green, blue, _ = cv2.mean(badge)
                    if not red < 100 < green < blue:
                        return None
                logger.debug(f"find: {res_name} {top_left=} {max_val=}")
                return top_left, va(top_left, (w, h))
            if res_name == "connecting":
                # 进驻信息面板从 x=1231 开始遮住提交提示，只复核仍可见的文字。
                # 高分文字和面板标题同时存在才判连接中，避免读取提交前的驻员。
                visible_width = 1231 - scope[0][0]
                visible_scope = scope[0], va(scope[0], (visible_width, h))
                visible = cropimg(self.gray, visible_scope)
                partial_score = cv2.matchTemplate(
                    visible, res[:, :visible_width], cv2.TM_CCOEFF_NORMED
                )[0, 0]
                if partial_score >= 0.9 and self.find("room_detail"):
                    return visible_scope
            return None

        dpi_aware = res in [
            "login_bilibili",
            "login_bilibili_privacy",
            "login_bilibili_entry",
            "login_bilibili_privacy_accept",
            "login_captcha",
            "control_central",
        ]
        if force_feature_match:
            dpi_aware = True

        if scope is None and threshold == 0.0:
            # if res == "arrange_check_in":
            #     scope = ((0, 350), (200, 530))
            #     threshold = 0.55
            if res == "arrange_check_in_on":
                scope = ((0, 350), (200, 530))
            elif res == "connecting":
                scope = ((1087, 978), (1430, 1017))
                threshold = 0.15
            elif res == "materiel_ico":
                scope = ((860, 60), (1072, 217))
            elif res == "training_completed":
                scope = ((550, 900), (800, 1080))
                threshold = 0.45
            elif res == "training_idle":
                scope = ((655, 965), (765, 1025))
                threshold = 0.45
            elif res == "ra/start_button":
                scope = ((1340, 915), (1875, 1024))
                threshold = 0.60
            elif res == "ra/continue_button":
                scope = ((1340, 915), (1875, 1024))
                threshold = 0.85

        res_img = loadres(res, True)
        if thres is not None:
            # 对图像二值化处理
            res_img = thres2(res_img, thres)
            matcher = Matcher(thres2(self.gray, thres))
        else:
            matcher = self.matcher
        ret = matcher.match(
            res_img,
            draw=draw,
            scope=scope,
            judge=judge,
            prescore=threshold,
            dpi_aware=dpi_aware,
            query_features=partial(
                resource_template_features,
                res,
                res_img,
                thres=thres,
                dpi_aware=dpi_aware,
            ),
        )
        if strict and ret is None:
            raise RecognizeError(f"Can't find '{res}'")
        return ret

    def find_confirm_button(self):
        reference = loadres("confirm")
        # 原按钮栏位于 (0, 683)，中央图标包含完整白圆、黑勾和窄边缘。
        local_scope = ((928, 25), (992, 89))
        scope = ((928, 708), (992, 772))
        expected = cropimg(reference, local_scope)
        actual = cropimg(self.img, scope)
        if actual.shape != expected.shape or not cmatch(actual, expected):
            return None
        score = vision_np.ssim(
            cv2.cvtColor(actual, cv2.COLOR_RGB2GRAY),
            cv2.cvtColor(expected, cv2.COLOR_RGB2GRAY),
        )
        if score >= 0.9:
            logger.debug(f"find: confirm foreground {scope=} {score=}")
            return scope
        return None

    def score(
        self,
        res: str,
        draw: bool = False,
        scope: tp.Scope = None,
        thres: int | None = None,
    ) -> Optional[List[float]]:
        """
        查找元素是否出现在画面中，并返回分数

        :param res: 待识别元素资源文件名
        :param draw: 是否将识别结果输出到屏幕
        :param scope: ((x0, y0), (x1, y1))，提前限定元素可能出现的范围
        :param thres: 是否在匹配前对图像进行二值化处理

        :return ret: 若匹配成功，则返回元素在游戏界面中出现的位置，否则返回 None
        """
        res_img = loadres(res, True)
        if thres is not None:
            # 对图像二值化处理
            res_img = thres2(res_img, thres)
            gray_img = cropimg(self.gray, scope)
            matcher = Matcher(thres2(gray_img, thres))
        else:
            matcher = self.matcher
        score = matcher.score(
            res_img,
            draw=draw,
            scope=scope,
            only_score=True,
            query_features=partial(
                resource_template_features, res, res_img, thres=thres
            ),
        )
        return score

    def template_match(
        self,
        res: str,
        scope: Optional[tp.Scope] = None,
        method: int = cv2.TM_CCOEFF_NORMED,
    ) -> Tuple[float, tp.Scope]:
        logger.debug(f"template_match: {res}")

        template = loadres(res, True)
        w, h = template.shape[::-1]

        if scope:
            x, y = scope[0]
            img = cropimg(self.gray, scope)
        else:
            x, y = (0, 0)
            img = self.gray

        result = cv2.matchTemplate(img, template, method)
        min_val, max_val, min_loc, max_loc = cv2.minMaxLoc(result)

        if method in [cv2.TM_SQDIFF, cv2.TM_SQDIFF_NORMED]:
            top_left = min_loc
            score = min_val
        else:
            top_left = max_loc
            score = max_val

        p1 = (top_left[0] + x, top_left[1] + y)
        p2 = (p1[0] + w, p1[1] + h)

        ret_val = (score, (p1, p2))
        logger.debug(f"template_match: {ret_val}")

        return ret_val


_SceneRule = tuple[tp.Res, int] | Callable[[Recognizer], int | None]


def _first_scene(recog: Recognizer, rules: tuple[_SceneRule, ...]) -> int | None:
    """只在未匹配时继续。明确返回 UNKNOWN 的画面无需检查焦点。"""
    for rule in rules:
        if callable(rule):
            scene = rule(recog)
            if scene is not None:
                return scene
        else:
            resource, scene = rule
            if recog.find(resource):
                return scene
    return None


def _match_login(recog: Recognizer) -> int | None:
    if not (recog.find("login_logo") and recog.find("hypergryph")):
        return None
    if recog.find("login_awake"):
        return Scene.LOGIN_QUICKLY
    if recog.find("login_account"):
        return Scene.LOGIN_MAIN
    return Scene.LOGIN_MAIN_NOENTRY


def _match_elimination_agency(recog: Recognizer) -> int | None:
    if recog.find("ope_elimi_agency_confirm") and recog.find("ope_elimi_agency_panel"):
        return Scene.OPERATOR_ELIMINATE_AGENCY
    return None


def _match_stationary_selection(recog: Recognizer) -> int | None:
    img = getattr(recog, "_img", None)
    if stationary_selection_confirm(img) is None:
        return None
    # 标题和按钮可能在切页时残留。遮罩、房间页签和另一种选人布局交给原规则判定。
    if overview_tab(img) or any(
        recog.find(marker)
        for marker in (
            "loading",
            "double_confirm/main",
            "arrange_confirm",
            "arrange_check_in_on",
            "recycle/dashboard",
            "arrange_order_options",
        )
    ):
        return None
    return Scene.INFRA_ARRANGE_ORDER


def _match_infra_view(recog: Recognizer) -> int | None:
    scene = _first_scene(recog, _INFRA_VIEW_RULES)
    # 加载标志可能误中进驻、房间详情或基建全局特征。仅在命中基建视角时核对固定位置的标志，避免误按返回。
    if scene is not None and recog.find("loading"):
        return Scene.LOADING
    return scene


def _match_infra_todo(recog: Recognizer) -> int | None:
    if recog.find("infra_todo", scope=((0, 1013), (241, 1080))):
        return Scene.INFRA_TODOLIST
    return None


def _match_infra_overview(recog: Recognizer) -> int | None:
    if overview_tab(getattr(recog, "_img", None)) or recog.find("infra_overview_in"):
        return Scene.INFRA_ARRANGE
    return None


def _match_terminal_main(recog: Recognizer) -> int | None:
    if recog._is_terminal_main():
        return Scene.TERMINAL_MAIN
    return None


def _match_credit_shop(recog: Recognizer) -> int | None:
    if not recog.find("credit_shop_countdown"):
        return None
    pixel = recog.img[870, 1530].reshape(1, 1, -1)
    hue = cv2.cvtColor(pixel, cv2.COLOR_RGB2HSV)[0, 0, 0]
    if 9 < hue < 19:
        return Scene.UNKNOWN
    return Scene.SHOP_CREDIT


def _match_arrange_order(recog: Recognizer) -> int | None:
    if (
        recog.find("arrange_order_options_scene", threshold=0.90)
        or recog.find("op_select_2")
        or recog.find("op_select_1")
    ):
        return Scene.INFRA_ARRANGE_ORDER
    return None


def _match_originite_recovery(recog: Recognizer) -> int | None:
    if recog.find("ope_recover_originite_on", scope=((1530, 120), (1850, 190))):
        return Scene.OPERATOR_RECOVER_ORIGINITE
    return None


def _match_double_confirm(recog: Recognizer) -> int | None:
    if not recog.find("double_confirm/main"):
        return None
    if recog.find("double_confirm/login_cancelled") and recog.find(
        "double_confirm/retry_login"
    ):
        return Scene.LOGIN_CANCELLED
    if recog.find("double_confirm/exit"):
        return Scene.EXIT_GAME
    if recog.find("double_confirm/friend"):
        return Scene.BACK_TO_FRIEND_LIST
    if recog.find("double_confirm/give_up"):
        return Scene.OPERATOR_GIVEUP
    if recog.find("double_confirm/infrastructure"):
        return Scene.LEAVE_INFRASTRUCTURE
    if recog.find("double_confirm/recruit"):
        return Scene.REFRESH_TAGS
    if recog.find("double_confirm/network"):
        return Scene.NETWORK_CHECK
    if recog.find("double_confirm/voice"):
        return Scene.DOWNLOAD_VOICE_RESOURCES
    return Scene.DOUBLE_CONFIRM


def _match_black_frame(recog: Recognizer) -> int | None:
    if not recog.is_black():
        return None
    if recog.last_scene == Scene.STARTUP_LOADING:
        return Scene.STARTUP_LOADING
    return Scene.LOADING


def _match_index(recog: Recognizer) -> int | None:
    if recog.detect_index_scene():
        return Scene.INDEX
    return None


def _match_announcement(recog: Recognizer) -> int | None:
    if recog.check_announcement():
        return Scene.ANNOUNCEMENT
    return None


def _match_login_captcha(recog: Recognizer) -> int | None:
    if captcha_panel_scope(recog.gray) is not None and recog.find("login_captcha"):
        return Scene.LOGIN_CAPTCHA
    return None


_INFRA_VIEW_RULES: tuple[_SceneRule, ...] = (
    # 房间页也会命中 infra_overview。先看固定范围内的关闭按钮，未命中再提取特征。
    ("arrange_check_in_on", Scene.INFRA_DETAILS),
    ("arrange_check_in", Scene.INFRA_DETAILS),
    ("room_detail", Scene.INFRA_DETAILS),
    ("arrange_check_in_small", Scene.INFRA_DETAILS),
    ("recycle/dashboard", Scene.INFRA_DETAILS),
    ("infra_overview", Scene.INFRA_MAIN),
)

# 家具分类选中后变为浅色，需要单独的模板。
_FACTORY_RULES: tuple[_SceneRule, ...] = (
    ("factory_dashboard", Scene.FACTORY_DASHBOARD),
    ("factory_formula", Scene.FACTORY_FORMULA),
    ("factory_furniture", Scene.FACTORY_FORMULA),
    ("factory_product_collect", Scene.FACTORY_PRODUCT_COLLECT),
    ("factory_tag", Scene.FACTORY_ROOM),
)

# 按画面遮挡关系依次判断。只保存资源名，匹配时仍由 find 读取当前模板。
_SCENE_RULES: tuple[_SceneRule, ...] = (
    # 连接中，优先级最高
    ("connecting", Scene.CONNECTING),
    ("clue/access_record", Scene.CLUE_ACCESS_RECORD),
    # 导航栏会覆盖在原场景上；下层的制造站收取等特征仍可能可见。
    ("nav_bar", Scene.NAVIGATION_BAR),
    # 登录画面底部的厂商标识会误命中基建待办等通用特征。
    # 先识别位置固定的登录元素，再判断游戏内场景。
    _match_login,
    ("login_loading", Scene.LOGIN_LOADING),
    ("12cadpa", Scene.LOGIN_START),
    ("login_connecting", Scene.LOGIN_LOADING),
    ("loading7", Scene.STARTUP_LOADING),
    ("startup_publisher_logo", Scene.STARTUP_LOADING),
    ("startup_title_banner", Scene.STARTUP_LOADING),
    # 固定区域匹配
    ("trade_strategy_select", Scene.TRADE_STRATEGY_SELECT),
    ("manufacture_product_change_confirm", Scene.MANUFACTURE_PRODUCT_CHANGE_CONFIRM),
    ("manufacture_product_select", Scene.MANUFACTURE_PRODUCT_SELECT),
    ("confirm", Scene.CONFIRM),
    ("drone", Scene.DRONE_ACCELERATE),
    ("order_label", Scene.ORDER_LIST),
    ("factory_collect", Scene.FACTORY_ROOMS),
    ("read_mail", Scene.MAIL),
    ("navigation/record_restoration", Scene.OPERATOR_CHOOSE_LEVEL),
    ("fight/refresh", Scene.OPERATOR_SUPPORT),
    ("ope_select_start", Scene.OPERATOR_SELECT),
    ("ope_eliminate", Scene.OPERATOR_ELIMINATE),
    # 其他画面的文字可能误命中弹窗标题；确认按钮也必须出现在固定位置。
    _match_elimination_agency,
    ("riic/report_title", Scene.RIIC_REPORT),
    ("control_central_assistants", Scene.CTRLCENTER_ASSISTANT),
    _match_stationary_selection,
    _match_infra_view,
    _match_infra_todo,
    ("clue/message_board_page", Scene.CLUE_MESSAGE_BOARD),
    ("clue", Scene.INFRA_CONFIDENTIAL),
    _match_infra_overview,
    ("arrange_confirm", Scene.INFRA_ARRANGE_CONFIRM),
    _match_terminal_main,
    ("open_recruitment", Scene.RECRUIT_MAIN),
    ("recruiting_instructions", Scene.RECRUIT_TAGS),
    _match_credit_shop,
    ("shop_credit_2", Scene.SHOP_OTHERS),
    ("shop_cart", Scene.SHOP_CREDIT_CONFIRM),
    ("skip", Scene.SKIP),
    ("depot", Scene.DEPOT),
    ("arrange_order_options", Scene.RIIC_OPERATOR_SELECT),
    _match_arrange_order,
    ("ope_recover_potion_on", Scene.OPERATOR_RECOVER_POTION),
    _match_originite_recovery,
    _match_double_confirm,
    ("mission_trainee_on", Scene.MISSION_TRAINEE),
    ("spent_credit", Scene.SHOP_UNLOCK_SCHEDULE),
    ("clue/daily", Scene.CLUE_DAILY),
    ("clue/receive", Scene.CLUE_RECEIVE),
    ("clue/give_away", Scene.CLUE_GIVE_AWAY),
    ("clue/summary", Scene.CLUE_SUMMARY),
    ("clue/filter_all", Scene.CLUE_PLACE),
    ("upgrade", Scene.UPGRADE),
    ("pull_once", Scene.HEADHUNTING),
    ("read_and_agree", Scene.AGREEMENT_UPDATE),
    ("next_step", Scene.AGREEMENT_UPDATE),
    _match_black_frame,
    # 模板匹配
    _match_index,
    ("materiel_ico", Scene.MATERIEL),
    ("loading", Scene.LOADING),
    ("loading2", Scene.LOADING),
    ("loading3", Scene.LOADING),
    ("loading4", Scene.LOADING),
    ("ope_start", Scene.OPERATOR_BEFORE),
    ("navigation/episode", Scene.OPERATOR_CHOOSE_LEVEL),
    ("navigation/collection/AP-1", Scene.OPERATOR_CHOOSE_LEVEL),
    ("navigation/collection/LS-1", Scene.OPERATOR_CHOOSE_LEVEL),
    ("navigation/collection/CA-1", Scene.OPERATOR_CHOOSE_LEVEL),
    ("navigation/collection/CE-1", Scene.OPERATOR_CHOOSE_LEVEL),
    ("navigation/collection/SK-1", Scene.OPERATOR_CHOOSE_LEVEL),
    ("navigation/collection/PR-A-1", Scene.OPERATOR_CHOOSE_LEVEL),
    ("navigation/collection/PR-B-1", Scene.OPERATOR_CHOOSE_LEVEL),
    ("navigation/collection/PR-C-1", Scene.OPERATOR_CHOOSE_LEVEL),
    ("navigation/collection/PR-D-1", Scene.OPERATOR_CHOOSE_LEVEL),
    ("ope_agency_going", Scene.OPERATOR_ONGOING),
    ("ope_finish", Scene.OPERATOR_FINISH),
    ("fight/use", Scene.OPERATOR_STRANGER_SUPPORT),
    ("business_card", Scene.BUSINESS_CARD),
    ("friend_list", Scene.FRIEND_LIST),
    ("credit_visiting", Scene.FRIEND_VISITING),
    ("ope_failed", Scene.OPERATOR_FAILED),
    ("mission_daily_on", Scene.MISSION_DAILY),
    ("mission_weekly_on", Scene.MISSION_WEEKLY),
    ("recruit/agent_token", Scene.RECRUIT_AGENT),
    ("recruit/agent_token_first", Scene.RECRUIT_AGENT),
    ("main_theme", Scene.TERMINAL_MAIN_THEME),
    ("episode", Scene.TERMINAL_EPISODE),
    ("biography", Scene.TERMINAL_BIOGRAPHY),
    ("collection", Scene.TERMINAL_COLLECTION),
    _match_announcement,
    # 特征匹配
    ("login_bilibili", Scene.LOGIN_BILIBILI),
    ("login_bilibili_privacy", Scene.LOGIN_BILIBILI_PRIVACY),
    # 启动背景的亮点与图案不能代替可用于裁剪的白色验证码面板。
    _match_login_captcha,
    *_FACTORY_RULES,
)
