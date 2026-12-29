import json
import re
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from arknights_mower import __rootdir__
from arknights_mower.data import stage_data_full
from arknights_mower.solvers.activity_navigation import (
    ActivityMapSearch,
    ActivityNavigation,
    ActivityStageUnavailable,
    resolve_activity_stage,
)
from arknights_mower.solvers.base_mixin import BaseMixin
from arknights_mower.utils import config, rapidocr
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.io_budget import io_timeout
from arknights_mower.utils.graph import SceneGraphSolver
from arknights_mower.utils.image import loadres, thres2
from arknights_mower.utils.log import logger
from arknights_mower.utils.nav_steps import (
    empty_nav_steps,
    load_nav_file,
    merge_nav_steps,
    select_replay_steps,
)
from arknights_mower.utils.scene import Scene
from arknights_mower.utils.stage_code_glyphs import read_stage_code
from arknights_mower.utils.stage_map_labels import read_map_stage_labels

# 剧情/故事「进入」按钮（OCR 常读成 "Story >>"）不是关卡入口，LLM 在线构建选它只会
# 录进没用的路由，从导航候选中剔除。"Story Line · XX" 章节名不带 ">>"，不受影响。
_NAV_ENTRY_EXCLUDE = ("story", "剧情")


def _is_story_entry(text) -> bool:
    """命中剧情入口按钮形态：以 ">>" 结尾且含 story/剧情 关键词。"""
    t = str(text).strip()
    return t.endswith(">>") and any(kw in t.lower() for kw in _NAV_ENTRY_EXCLUDE)


class NavigationSolver(SceneGraphSolver, BaseMixin):
    def _activity_end_ts(self):
        if not self.stage_meta:
            return None
        end_ts = self.stage_meta.get("endTs")
        if isinstance(end_ts, dict):
            return end_ts.get("endTs")
        if isinstance(end_ts, (int, float)):
            return end_ts
        return None

    def should_use_llm_navigation(self) -> bool:
        end_ts = self._activity_end_ts()
        logger.debug(
            "判断是否使用LLM导航 | stageType=%s endTs=%s now=%s",
            self.stageType,
            end_ts,
            datetime.now().timestamp(),
        )
        return (self.stageType == "UNKNOWN" or self.stage_meta is None) or (
            self.stageType == "ACTIVITY"
            and end_ts is not None
            and end_ts > datetime.now().timestamp()
        )

    def run(self, name: str):
        logger.debug("Start: 关卡导航")
        self.success = False
        self.name = name
        try:
            self.stage_meta = resolve_activity_stage(name)
        except ActivityStageUnavailable as exc:
            logger.info("%s", exc)
            return False
        self.stageType = (
            "UNKNOWN" if not self.stage_meta else self.stage_meta.get("stageType")
        )
        logger.debug(
            "Navigation target=%s stageType=%s zone=%s subTitle=%s",
            self.name,
            self.stageType,
            None if not self.stage_meta else self.stage_meta.get("zoneNameSecond"),
            None if not self.stage_meta else self.stage_meta.get("subTitle"),
        )
        self.nav_steps = []
        self.nav_route_success = False
        self._suppress_nav_recording = False
        self._activity_entry_done = False
        self._activity_entry_failed = False
        self._builder_attempted = False
        self._activity_stage_opened = False
        self.scene_graph_navigation(Scene.TERMINAL_MAIN)
        # rapid OCR: 如果右下角显示“上次作战”的关卡名与目标相同，直接点击进入
        if self.name == "Annihilation":
            logger.debug("skip last battle OCR for annihilation navigation")
        else:
            logger.debug("尝试使用rapid OCR识别上次作战")
        if rapidocr.engine and self.name != "Annihilation":
            x0, y0, x1, y1 = 1680, 840, 1895, 945
            region = self.recog.img[y0:y1, x0:x1]
            ocr_raw = rapidocr.engine(region, use_det=True, use_cls=False, use_rec=True)
            ocr_result = ocr_raw[0] if isinstance(ocr_raw, tuple) else ocr_raw

            texts = []
            for item in ocr_result or []:
                try:
                    txt = None
                    if (
                        isinstance(item, (list, tuple))
                        and len(item) >= 2
                        and isinstance(item[1], str)
                    ):
                        txt = item[1]
                        logger.debug(f"ocr识别结果: {txt}")
                    if txt:
                        texts.append(txt.strip())
                except Exception:
                    continue
            logger.debug(f"上次作战OCR: {texts}")
            if self.name in texts:
                logger.debug("识别到上次作战与目标相同，尝试点击进入")
                self.tap((self.recog.w * 0.88, self.recog.h * 0.81), interval=0.5)
                self.success = True

        super().run()
        if self.success and self.nav_steps:
            self.persist_nav_steps()
        return self.success

    def _read_stage_detail_code(self) -> str | None:
        """Read the operation header only after the Start Operation button appears."""
        self.recog.update()
        for attempt in range(5):
            io_timeout(0)
            if self.find("ope_start"):
                code = read_stage_code(self.recog.img)
                if code:
                    return code
            if attempt < 4:
                self.sleep(io_timeout(0.4))
        return None

    def confirm_selected_stage(self) -> bool:
        target = self.normalize_stage_text(self.name)
        observed = self._read_stage_detail_code()
        if observed is None:
            logger.warning("未能读取 %s 的详情页关号", target)
            return False
        if observed == target:
            return True

        logger.warning("目标关卡 %s，详情页显示 %s，返回地图重新选关", target, observed)
        io_timeout(0)
        self.back()
        if self.find("ope_start") or not self.find_target_stage_after_entry(target):
            return False
        observed = self._read_stage_detail_code()
        if observed != target:
            logger.warning(
                "重新选择 %s 后未确认目标关卡，详情页关号=%s", target, observed
            )
        return observed == target

    def transition(self):
        if (scene := self.scene()) == Scene.TERMINAL_MAIN:
            logger.debug(
                f"TERMINAL_MAIN flags: done={self._activity_entry_done}, failed={self._activity_entry_failed}, "
                f"stageType={self.stageType}, has_meta={self.stage_meta is not None}"
            )
            if self.name == "Annihilation":
                if self.enter_annihilation_from_terminal_main():
                    self.success = True
                    return True
                logger.warning("annihilation navigation failed on terminal main")
                return True
            # DAILY/ACTIVITY/MAIN 或未知关卡：优先快速入口，再回放，再在线构建
            if not self._activity_entry_done and (
                self.stage_meta is None
                or self.stageType in {"ACTIVITY", "MAIN", "DAILY"}
            ):
                logger.debug("进入 try_activity_entry")
                if self.try_activity_entry():
                    # Entry-building success means same-pattern page is reached.
                    # Exact stage positioning (left/right swipe) is the final step.
                    if (
                        self.is_stage_code(self.name)
                        and not self._activity_stage_opened
                    ):
                        self.find_target_stage_after_entry(self.name)
                    return
            if self._activity_entry_failed:
                logger.info("活动入口构建失败，终止本次导航，避免终端主界面循环")
                return True
            if self.stageType == "MAIN":
                self.tap_terminal_button("main_theme")
            elif self.stageType == "ACTIVITY" and self.stage_meta.get("endTs") is None:
                self.tap_terminal_button("main_theme")
            elif self.stageType == "DAILY":
                self.tap_terminal_button("collection")
        elif scene == Scene.OPERATOR_ELIMINATE:
            if self.name != "Annihilation":
                self.back()
                return
            self.success = True
            return True
        elif scene == Scene.OPERATOR_CHOOSE_LEVEL:
            non_black_count = cv2.countNonZero(thres2(self.recog.gray, 10))
            non_black_ratio = non_black_count / (1920 * 1080)
            logger.debug(f"{non_black_ratio=}")
            if non_black_ratio < 0.1:
                self.sleep()
                return
            if self.is_stage_code(self.name) and self.find_target_stage_after_entry(
                self.name
            ):
                self.success = True
                return True
            self.back()
            return
        elif scene == Scene.OPERATOR_BEFORE:
            return self.success
        elif scene in self.waiting_scene:
            self.waiting_solver()
        else:
            # LLM 导航会进入活动页，这些页面场景识别为 UNKNOWN；导航已成功
            # （success）就别退回终端主界面，直接结束，否则会退掉刚进入的活动页
            if self.success:
                return True
            self.scene_graph_navigation(Scene.TERMINAL_MAIN)

    def enter_annihilation_from_terminal_main(self) -> bool:
        if not rapidocr.engine:
            logger.warning("rapidocr is unavailable, cannot locate annihilation entry")
            self.success = False
            return False

        try:
            self.recog.save_screencap("terminal_main_annihilation")
        except Exception:
            pass

        x0, y0, x1, y1 = self.recog.w // 2, 0, self.recog.w, self.recog.h
        region = self.recog.img[y0:y1, x0:x1]
        ocr_raw = rapidocr.engine(region, use_det=True, use_cls=False, use_rec=True)
        ocr_result = ocr_raw[0] if isinstance(ocr_raw, tuple) else ocr_raw

        raw_candidates = []
        matches = []
        for item in ocr_result or []:
            if not isinstance(item, (list, tuple)) or len(item) < 2:
                continue
            box, text = item[0], str(item[1]).strip()
            score = float(item[2]) if len(item) > 2 else 0.0
            raw_candidates.append((text, round(score, 3)))
            if "合成玉" not in text:
                continue
            try:
                xs = [p[0] + x0 for p in box]
                ys = [p[1] + y0 for p in box]
                center = (int(sum(xs) / len(xs)), int(sum(ys) / len(ys)))
            except Exception:
                continue
            matches.append({"text": text, "center": center, "score": score})

        logger.debug(
            "annihilation terminal main raw OCR texts | candidates=%s",
            raw_candidates,
        )
        logger.debug(
            "annihilation entry OCR matches on terminal main | matches=%s",
            [(m["text"], m["center"], round(m["score"], 3)) for m in matches],
        )
        if not matches:
            logger.warning(
                "annihilation entry OCR did not find 合成玉 on terminal main"
            )
            self.success = False
            return False

        chosen = max(matches, key=lambda x: x["score"])
        logger.debug(
            "click annihilation entry by OCR | text=%s | center=%s | score=%.3f",
            chosen["text"],
            chosen["center"],
            chosen["score"],
        )
        self.tap(chosen["center"], interval=0.5)
        self.wait_for_scene_stable(timeout_seconds=3, interval_seconds=0.2)
        logger.debug(
            "annihilation entry click completed | text=%s | center=%s",
            chosen["text"],
            chosen["center"],
        )
        return True

    def try_activity_entry(self) -> bool:
        """
        运行时策略：
        1) 先尝试快速入口（490,1014 或 DAILY 800,1014）
        2) 再尝试历史步骤回放
        3) 回放失败后在线构建一次并更新 json
        """
        if not rapidocr.engine:
            logger.debug("rapidocr 未初始化，跳过活动入口 OCR")
            return False
        self._activity_entry_done = True
        logger.debug(
            "try_activity_entry: target=%s stageType=%s builder_attempted=%s",
            self.name,
            self.stageType,
            self._builder_attempted,
        )

        if self.try_quick_entry_from_main():
            logger.debug("快速入口命中，导航成功")
            self.success = True
            return True

        if self.try_replay_nav_steps():
            logger.info("命中历史导航步骤，导航成功")
            self.success = True
            return True

        if not self._builder_attempted:
            self._builder_attempted = True
            logger.info("历史回放失败，开始在线构建一次导航步骤")
            ok = self.try_build_nav_steps_once()
            if ok:
                self.success = True
                self.persist_nav_steps()
                return True

        self._activity_entry_failed = True
        logger.debug("在线构建失败，终止本次导航")
        return False

    def activity_entry_names(self) -> set[str]:
        return ActivityNavigation(self).entry_names()

    def enter_activity_from_terminal(self) -> bool:
        return ActivityNavigation(self).enter_from_terminal()

    def try_quick_entry_from_main(self) -> bool:
        if self.scene() != Scene.TERMINAL_MAIN:
            return False
        prev_suppress = self._suppress_nav_recording
        self._suppress_nav_recording = True
        try:
            if self.stageType == "ACTIVITY":
                self._activity_stage_opened = ActivityNavigation(self).open_stage(
                    self.name
                )
                return self._activity_stage_opened
            if self.should_use_llm_navigation():
                logger.debug(
                    "skip quick entry and use llm navigation | target=%s | stageType=%s | endTs=%s",
                    self.name,
                    self.stageType,
                    self._activity_end_ts(),
                )
                return False
            # Quick entry is runtime-only and should not be persisted into trie steps.
            logger.debug(
                "尝试快速入口: stageType=%s zone=%s",
                self.stageType,
                None if not self.stage_meta else self.stage_meta.get("zoneNameSecond"),
            )
            if self.stageType == "DAILY":
                self.tap((800, 1014), interval=0.2)
            else:
                self.tap((490, 1014), interval=0.2)
            self.wait_for_scene_stable(timeout_seconds=5, interval_seconds=0.2)
            zone = (self.stage_meta or {}).get("zoneNameSecond")
            if not zone:
                return False
            if self.stageType == "DAILY":
                zone_candidate = self.find_zone_candidate_with_swipe(zone, max_swipes=2)
                if not zone_candidate:
                    logger.debug("快速入口未找到 DAILY zone OCR，进入后续策略")
                    return False
                logger.debug(
                    "快速入口 DAILY OCR命中: text=%s center=%s",
                    zone_candidate.get("text"),
                    zone_candidate.get("center"),
                )
                moved = self.tap_and_detect_page_move(
                    zone_candidate["center"], zone_candidate["text"], record_step=False
                )
                if not moved:
                    raise RuntimeError(
                        "DAILY zone matched by OCR but click did not change page: "
                        f"target={zone} matched={zone_candidate.get('text')}"
                    )
                if self.is_stage_code(self.name):
                    return self.find_target_stage_after_entry(self.name, max_swipes=3)
                return True
            key = f"navigation/stage/{zone}"
            logger.debug(f"快速入口图片匹配: key={key}")
            pos = self.find_stage_banner(zone)
            if not pos:
                logger.debug("快速入口未找到 zone 图片，进入后续策略")
                return False
            moved = self.tap_and_detect_page_move(pos[0], zone, record_step=False)
            if not moved:
                logger.debug("快速入口图片命中但不可点击（页面未跳转）")
                return False
            # Quick entry may land on overview first; try subtitle/chapter entry once.
            self.click_subtitle_if_needed()
            if self.is_stage_code(self.name):
                return self.find_target_stage_after_entry(self.name, max_swipes=3)
            return True
        finally:
            self._suppress_nav_recording = prev_suppress

    def try_build_nav_steps_once(self) -> bool:
        # Build navigation route (to pattern page) once.
        if self.should_use_llm_navigation():
            logger.debug(
                "use activity navigation builder | target=%s | stageType=%s | endTs=%s",
                self.name,
                self.stageType,
                self._activity_end_ts(),
            )
            logger.info(
                "在线构建导航 | 目标=%s | 类别=%s | 走 LLM 路径",
                self.name,
                self.stageType or "UNKNOWN",
            )
            return self.build_unknown_nav_steps_via_llm()
        logger.info(
            "在线构建导航 | 目标=%s | 类别=%s | 走规则路径",
            self.name,
            self.stageType or "UNKNOWN",
        )
        if self.stageType == "DAILY":
            return self.build_daily_nav_steps()
        return self.build_activity_or_main_nav_steps()

    def back_to_terminal_main(self, max_back: int = 12) -> bool:
        for _ in range(max_back):
            if self.scene() != Scene.UNKNOWN:
                break
            self.back(0.4)
            self.wait_for_scene_stable(timeout_seconds=2, interval_seconds=0.2)
        self.scene_graph_navigation(Scene.TERMINAL_MAIN)
        return self.scene() == Scene.TERMINAL_MAIN

    def build_unknown_nav_steps_via_llm(self, max_attempts: int = 9) -> bool:
        # Stage A: from TERMINAL_MAIN enter event/main summary page.
        # Stage B: from summary select subtitle/entry page.
        # Stage C: verify pattern page reached (pattern_only=True).
        logger.debug("构建 UNKNOWN 导航步骤：MAIN OCR + LLM 排序入口")
        if not self.back_to_terminal_main():
            logger.debug("UNKNOWN 导航失败：无法回到终端主界面")
            return False

        candidates = self.collect_terminal_ocr_candidates(save_shot=True)
        if not candidates:
            logger.debug("UNKNOWN 导航失败：MAIN OCR 为空")
            return False

        ranked = self.rank_activity_candidates(
            candidates, top_k=min(max_attempts, len(candidates))
        )
        logger.debug(
            f"UNKNOWN 导航候选数={len(candidates)} 尝试上限={max_attempts} top={[c.get('text', '') for c in ranked]}"
        )
        main_sig = self.ocr_signature(candidates)
        failed_main_attempts = set()
        failed_sub_attempts = set()

        for idx, cand in enumerate(ranked[:max_attempts], start=1):
            main_checkpoint = len(self.nav_steps)
            text = cand.get("text", "")
            center = cand.get("center")
            main_key = (main_sig, self.normalize_stage_text(text))
            if main_key in failed_main_attempts:
                logger.debug(
                    f"UNKNOWN MAIN入口尝试[{idx}] 跳过（同页同候选已失败） text={text}"
                )
                continue
            logger.debug(f"UNKNOWN MAIN入口尝试[{idx}/{max_attempts}] text={text}")
            moved = self.tap_and_detect_page_move(center, text, record_step=True)
            if not moved:
                self.nav_steps = self.nav_steps[:main_checkpoint]
                failed_main_attempts.add(main_key)
                logger.debug(f"UNKNOWN MAIN入口尝试[{idx}] 无跳转，换下一个候选")
                continue
            logger.debug(f"UNKNOWN 已进入活动summary: by='{text}'")

            if self.is_stage_code(self.name) and self.find_target_stage_after_entry(
                self.name, max_swipes=4, pattern_only=True
            ):
                logger.debug(f"UNKNOWN 导航成功：summary直检命中 {self.name}")
                return True

            sub_candidates = self.collect_terminal_ocr_candidates(save_shot=False)
            if not sub_candidates:
                logger.debug("UNKNOWN summary OCR 为空，切换下一个MAIN候选")
                self.nav_steps = self.nav_steps[:main_checkpoint]
                failed_main_attempts.add(main_key)
                if not self.back_to_terminal_main(max_back=4):
                    logger.debug("UNKNOWN 导航失败：无法回到终端主界面")
                    return False
                continue

            sub_ranked = self.rank_activity_candidates(
                sub_candidates, top_k=min(max_attempts, len(sub_candidates))
            )
            sub_sig = self.ocr_signature(sub_candidates)
            logger.debug(
                f"UNKNOWN summary候选数={len(sub_candidates)} top={[c.get('text', '') for c in sub_ranked]}"
            )
            back_to_main_during_sub = False
            for sub_idx, sub_cand in enumerate(sub_ranked[:max_attempts], start=1):
                checkpoint = len(self.nav_steps)
                sub_text = sub_cand.get("text", "")
                sub_center = sub_cand.get("center")
                sub_key = (main_sig, sub_sig, self.normalize_stage_text(sub_text))
                if sub_key in failed_sub_attempts:
                    logger.debug(
                        f"UNKNOWN subtitle尝试[{sub_idx}] 跳过（同页同候选已失败） text={sub_text}"
                    )
                    continue
                logger.debug(
                    f"UNKNOWN subtitle尝试[{sub_idx}/{max_attempts}] text={sub_text}"
                )
                moved = self.tap_and_detect_page_move(
                    sub_center, sub_text, record_step=True
                )
                if not moved:
                    self.nav_steps = self.nav_steps[:checkpoint]
                    failed_sub_attempts.add(sub_key)
                    logger.debug(
                        f"UNKNOWN subtitle尝试[{sub_idx}] 无跳转，换下一个候选"
                    )
                    continue
                if self.is_stage_code(self.name) and self.find_target_stage_after_entry(
                    self.name, max_swipes=4, pattern_only=True
                ):
                    logger.debug(
                        f"UNKNOWN 导航成功：subtitle候选[{sub_idx}] 命中 {self.name}"
                    )
                    return True
                self.nav_steps = self.nav_steps[:checkpoint]
                failed_sub_attempts.add(sub_key)
                self.back(0.4)
                self.wait_for_scene_stable(timeout_seconds=2, interval_seconds=0.2)
                if self.scene() == Scene.TERMINAL_MAIN:
                    logger.debug("UNKNOWN subtitle尝试后回到MAIN，切换下一个MAIN候选")
                    back_to_main_during_sub = True
                    failed_main_attempts.add(main_key)
                    break

            if back_to_main_during_sub:
                self.nav_steps = self.nav_steps[:main_checkpoint]
                continue

            self.nav_steps = self.nav_steps[:main_checkpoint]
            failed_main_attempts.add(main_key)
            if not self.back_to_terminal_main(max_back=4):
                logger.debug("UNKNOWN 导航失败：无法回到终端主界面")
                return False

        logger.debug("UNKNOWN 导航失败：MAIN候选与summary候选均未命中目标")
        return False

    def find_stage_banner(self, zone_name: str, scope=None):
        found = self.find_stage_banner_image(zone_name, scope=scope)
        if found or self.stageType != "ACTIVITY":
            return found
        navigator = ActivityNavigation(self)
        if zone_name != navigator.activity:
            return None
        return navigator.find_banner(scope)

    def find_stage_banner_image(self, zone_name: str, scope=None):
        key = f"navigation/stage/{zone_name}"
        template_path = (
            Path(__rootdir__)
            / "resources"
            / "navigation"
            / "stage"
            / f"{zone_name}.png"
        )
        if not template_path.exists():
            logger.debug(f"stage banner 模板不存在，跳过图片匹配: {template_path}")
            return None
        # Baseline attempt first.
        try:
            pos = self.find(key, scope=scope)
        except Exception:
            pos = None
        if pos:
            return pos

        # Adaptive scale fallback with per-zone learned hint.
        if not hasattr(self, "_stage_scale_hint"):
            self._stage_scale_hint = {}
        hint = float(self._stage_scale_hint.get(zone_name, 1.15))
        raw_scales = [hint, hint * 0.95, hint * 1.05, 1.0, 1.1, 1.15, 1.2, 1.3]
        scales = []
        for s in raw_scales:
            s = max(0.80, min(1.60, s))
            if all(abs(s - x) > 1e-3 for x in scales):
                scales.append(s)

        template = loadres(key, True)
        for scale in scales:
            interp = cv2.INTER_LINEAR if scale >= 1.0 else cv2.INTER_AREA
            scaled = cv2.resize(
                template, None, fx=scale, fy=scale, interpolation=interp
            )
            rect = self.recog.matcher.match(
                scaled,
                scope=scope,
                prescore=0.60,
                dpi_aware=True,
                judge=True,
            )
            if rect:
                self._stage_scale_hint[zone_name] = scale
                logger.debug(
                    f"stage匹配成功 zone={zone_name} scale={scale:.2f} (hint updated)"
                )
                return rect
        return None

    def find_zone_candidate_with_swipe(self, zone_name: str, max_swipes: int = 2):
        # OCR search with one right-swipe and one left-swipe fallback.
        for i in range(max_swipes + 1):
            candidates = self.collect_terminal_ocr_candidates(save_shot=(i == 0))
            matched = []
            zone_norm = re.sub(r"\s+", "", zone_name)
            for c in candidates:
                text = str(c.get("text", "")).strip()
                text_norm = re.sub(r"\s+", "", text)
                if not text_norm or not zone_norm:
                    continue
                if zone_norm in text_norm or text_norm in zone_norm:
                    match_score = 2 if zone_norm == text_norm else 1
                    matched.append({**c, "_zone_match_score": match_score})
            if matched:
                return max(
                    matched,
                    key=lambda x: (x.get("_zone_match_score", 0), x.get("score", 0)),
                )
            if i == 0:
                self.swipe_noinertia((900, 540), (700, 0))
                self.record_nav_step("swipe", start=(900, 540), vector=(700, 0))
                self.wait_for_scene_stable(timeout_seconds=3, interval_seconds=0.2)
            elif i == 1:
                self.swipe_noinertia((900, 540), (-700, 0))
                self.record_nav_step("swipe", start=(900, 540), vector=(-700, 0))
                self.wait_for_scene_stable(timeout_seconds=3, interval_seconds=0.2)
        return None

    def build_daily_nav_steps(self) -> bool:
        logger.debug("构建 DAILY 导航步骤")
        if self.scene() != Scene.TERMINAL_MAIN:
            self.scene_graph_navigation(Scene.TERMINAL_MAIN)
        self.tap((800, 1014), interval=0.2)
        self.record_nav_step("tap", pos=(800, 1014), text="daily_entry")
        self.wait_for_scene_stable(timeout_seconds=5, interval_seconds=0.2)
        zone = (self.stage_meta or {}).get("zoneNameSecond")
        logger.debug("DAILY 导航目标: stage=%s zone=%s", self.name, zone)
        if not zone:
            return False
        zone_candidate = self.find_zone_candidate_with_swipe(zone, max_swipes=2)
        if not zone_candidate:
            logger.debug("DAILY 未找到 zoneNameSecond")
            return False
        logger.debug(
            "DAILY 命中 zone 候选: text=%s center=%s",
            zone_candidate.get("text"),
            zone_candidate.get("center"),
        )
        moved = self.tap_and_detect_page_move(
            zone_candidate["center"], zone_candidate["text"]
        )
        if not moved:
            raise RuntimeError(
                "DAILY zone matched by OCR but click did not change page: "
                f"target={zone} matched={zone_candidate.get('text')}"
            )
        if self.is_stage_code(self.name):
            return self.find_target_stage_after_entry(
                self.name, max_swipes=6, pattern_only=True
            )
        return True

    def open_activity_overview_until_ready(self, max_taps: int = 8) -> bool:
        # Keep tapping top-right switch until open-time page is detected.
        for _ in range(max_taps):
            if self.find("navigation/orderby_time"):
                return True
            self.tap((1690, 65), interval=0.2)
            self.record_nav_step("tap", pos=(1690, 65), text="open_overview")
            self.wait_for_scene_stable(timeout_seconds=3, interval_seconds=0.2)
        return self.find("navigation/orderby_time")

    def find_stage_image_and_enter(
        self, zone_name: str, max_swipes: int = 10, *, confirm_entry=None
    ) -> bool:
        key = f"navigation/stage/{zone_name}"
        logger.debug(
            f"find_stage_image_and_enter start: zone={zone_name}, key={key}, max_swipes={max_swipes}"
        )
        last_view = None
        stagnant_rounds = 0
        for i in range(max_swipes + 1):
            pos = self.find_stage_banner(zone_name)
            logger.debug(f"find_stage_image_and_enter round={i}, pos_found={bool(pos)}")
            if pos:
                if confirm_entry is not None:
                    self.tap(pos[0], interval=0.2)
                    return confirm_entry()
                moved = self.tap_and_detect_page_move(pos[0], zone_name)
                logger.debug(
                    f"find_stage_image_and_enter tap result: moved={moved}, zone={zone_name}"
                )
                if moved:
                    logger.debug(
                        f"find_stage_image_and_enter success: zone={zone_name}"
                    )
                    return True
            if i < max_swipes:
                # Overlap scan: primary + micro swipe to cover half-visible banners.
                logger.debug(
                    f"find_stage_image_and_enter swipe down(primary): round={i}, zone={zone_name}"
                )
                self.swipe_noinertia((960, 700), (0, -910))
                self.record_nav_step("swipe", start=(960, 700), vector=(0, -910))
                self.wait_for_scene_stable(timeout_seconds=2, interval_seconds=0.2)
                logger.debug(
                    f"find_stage_image_and_enter swipe down(micro): round={i}, zone={zone_name}"
                )
                self.swipe_noinertia((960, 700), (0, -280))
                self.record_nav_step("swipe", start=(960, 700), vector=(0, -280))
                self.wait_for_scene_stable(timeout_seconds=2, interval_seconds=0.2)

                # Stop early when view is stagnant (likely reached bottom).
                current_view = cv2.resize(self.recog.gray, (96, 54))
                if last_view is not None and np.array_equal(current_view, last_view):
                    stagnant_rounds += 1
                else:
                    stagnant_rounds = 0
                last_view = current_view
                if stagnant_rounds >= 2:
                    logger.debug(
                        "find_stage_image_and_enter stop: viewport stagnant, likely at bottom"
                    )
                    break
        logger.debug(f"find_stage_image_and_enter failed: zone={zone_name}")
        return False

    def click_subtitle_if_needed(self) -> None:
        # Some events require one more subtitle click before stage list appears.
        # Prefer metadata subtitle match; fallback to LLM-ranked entry candidates.
        subtitle = (self.stage_meta or {}).get("subTitle")
        candidates = self.collect_terminal_ocr_candidates(save_shot=False)
        logger.debug(
            "click_subtitle_if_needed: subtitle=%s candidate_count=%s",
            subtitle,
            len(candidates),
        )
        if not candidates:
            logger.debug("summary OCR 为空，无法选择第二入口")
            return

        if not subtitle:
            # No metadata subtitle -> use LLM ranking directly.
            top_k = min(5, len(candidates))
            ranked = self.rank_activity_candidates(candidates, top_k=top_k)
            logger.debug(
                f"无 subtitle，使用LLM选择第二入口 top={[c.get('text', '') for c in ranked]}"
            )
            for idx, cand in enumerate(ranked, start=1):
                moved = self.tap_and_detect_page_move(cand["center"], cand["text"])
                logger.debug(
                    f"无 subtitle，LLM候选[{idx}/{top_k}] moved={moved} text={cand.get('text', '')}"
                )
                if moved:
                    return
            return

        matched = [c for c in candidates if subtitle in c["text"]]
        if matched:
            chosen = max(matched, key=lambda x: x["score"])
            logger.debug(
                "subtitle 直接命中: subtitle=%s text=%s center=%s",
                subtitle,
                chosen.get("text"),
                chosen.get("center"),
            )
            self.tap(chosen["center"], interval=0.2)
            self.record_nav_step("tap", pos=chosen["center"], text=chosen["text"])
            self.wait_for_scene_stable(timeout_seconds=3, interval_seconds=0.2)
            return
        logger.debug(f"有 subtitle={subtitle}，但OCR未命中，回退LLM尝试第二入口")
        top_k = min(5, len(candidates))
        ranked = self.rank_activity_candidates(candidates, top_k=top_k)
        for idx, cand in enumerate(ranked, start=1):
            moved = self.tap_and_detect_page_move(cand["center"], cand["text"])
            logger.debug(
                f"subtitle fallback LLM候选[{idx}/{top_k}] moved={moved} text={cand.get('text', '')}"
            )
            if moved:
                return

    def build_activity_or_main_nav_steps(self) -> bool:
        logger.debug("构建 ACTIVITY/MAIN 导航步骤")
        if self.scene() != Scene.TERMINAL_MAIN:
            self.tap((120, 1014), interval=0.2)
        self.tap((490, 1014), interval=0.2)
        self.record_nav_step("tap", pos=(490, 1014), text="main_entry")

        zone = (self.stage_meta or {}).get("zoneNameSecond")
        logger.debug(
            "ACTIVITY/MAIN 导航目标: stage=%s zone=%s subTitle=%s",
            self.name,
            zone,
            None if not self.stage_meta else self.stage_meta.get("subTitle"),
        )
        # if zone:
        #     # 快速路径：最近作战可直达
        #     candidates = self.collect_terminal_ocr_candidates(save_shot=False)
        #     matched = [c for c in candidates if zone in c["text"]]
        #     if matched:
        #         chosen = max(matched, key=lambda x: x["score"])
        #         moved = self.tap_and_detect_page_move(chosen["center"], chosen["text"])
        #         if moved and (
        #             not self.is_stage_code(self.name)
        #             or self.find_target_stage_after_entry(self.name, max_swipes=3)
        #         ):
        #             return True

        if not self.open_activity_overview_until_ready(max_taps=8):
            logger.debug("未进入 open_time 页面")
            return False
        if zone and not self.find_stage_image_and_enter(zone, max_swipes=10):
            logger.debug("stage 图片匹配失败")
            return False
        self.click_subtitle_if_needed()
        if self.is_stage_code(self.name):
            return self.find_target_stage_after_entry(
                self.name, max_swipes=6, pattern_only=True
            )
        return True

    def is_stage_code(self, text: str) -> bool:
        return (
            re.match(r"^[A-Z0-9]+(?:-[A-Z0-9]+)+$", self.normalize_stage_text(text))
            is not None
        )

    def normalize_stage_text(self, text: str) -> str:
        if not isinstance(text, str):
            return ""
        # Ignore case only; keep all non-case characters for exact matching.
        return text.strip().upper()

    def stage_pattern_stem(self, stage_text: str) -> str:
        """
        Use everything before the last '-' as pattern stem.
        Examples: 0-1 -> 0-, EP-EX-3 -> EP-EX-.
        """
        norm = self.normalize_stage_text(stage_text)
        if "-" not in norm:
            return f"{norm}-"
        head, _, _ = norm.rpartition("-")
        return f"{head}-"

    def collect_terminal_ocr_candidates(self, save_shot: bool = False) -> list[dict]:
        if save_shot:
            try:
                self.recog.save_screencap("terminal_main")
            except Exception:
                pass
        candidates = []

        if self.scene() == Scene.TERMINAL_MAIN:
            ocr_blocks = [
                ((0, 750), (1400, 950)),
                ((810, 100), (1400, 750)),
            ]
        else:
            ocr_blocks = [
                ((0, 0), (self.recog.w, self.recog.h)),
            ]

        for block in ocr_blocks:
            (x0, y0), (x1, y1) = block
            roi = self.recog.img[y0:y1, x0:x1]
            ocr_raw = rapidocr.engine(roi, use_det=True, use_cls=False, use_rec=True)
            ocr_result = ocr_raw[0] if isinstance(ocr_raw, tuple) else ocr_raw
            for item in ocr_result or []:
                if not isinstance(item, (list, tuple)) or len(item) < 2:
                    continue
                box, text = item[0], item[1]
                if not text:
                    continue
                try:
                    xs = [p[0] + x0 for p in box]
                    ys = [p[1] + y0 for p in box]
                    center = (int(sum(xs) / len(xs)), int(sum(ys) / len(ys)))
                except Exception:
                    continue
                score = float(item[2]) if len(item) > 2 else 0.0
                if _is_story_entry(text):
                    continue
                candidates.append(
                    {"text": str(text).strip(), "center": center, "score": score}
                )

        logger.debug(f"OCR候选 count={len(candidates)}")
        return candidates

    def ocr_signature(self, candidates: list[dict]) -> tuple[str, ...]:
        counter = {}
        for c in candidates:
            text = self.normalize_stage_text(c.get("text", ""))
            if not text:
                continue
            counter[text] = counter.get(text, 0) + 1
        return tuple(f"{k}:{v}" for k, v in sorted(counter.items()))

    def rank_activity_candidates(
        self, candidates: list[dict], top_k: int = 3
    ) -> list[dict]:
        llm_ranked_indices = []
        try:
            from arknights_mower.agent.rank_activity_entries import (
                rank_activity_entries_with_agent,
            )

            llm_ranked_indices = rank_activity_entries_with_agent(
                target_stage=self.name,
                stage_meta=self.stage_meta or {},
                ocr_items=candidates,
                api_key=config.conf.resolved_ai_key,
            )
        except (MowerExit, InterruptedError):
            raise
        except Exception as e:
            io_timeout(0)
            logger.debug(f"LLM 入口排序不可用，回退规则打分: {e}")
        if llm_ranked_indices:
            llm_texts = [
                candidates[i]["text"]
                for i in llm_ranked_indices
                if isinstance(i, int) and 0 <= i < len(candidates)
            ]
            logger.debug(
                f"LLM ranking indices={llm_ranked_indices} texts={llm_texts[:5]}"
            )
        else:
            logger.debug("LLM ranking 为空，使用规则分")

        targets = {self.name}
        if self.stage_meta:
            for key in ("zoneNameSecond", "zoneNameFirst", "name", "subTitle"):
                val = self.stage_meta.get(key)
                if val:
                    targets.add(str(val))

        ranked = []
        for idx, c in enumerate(candidates):
            score = float(c.get("score", 0))
            text = c.get("text", "")
            if any(t and t in text for t in targets):
                score += 3.0
            if idx in llm_ranked_indices:
                # LLM排序越靠前，额外分越高
                rank_pos = llm_ranked_indices.index(idx)
                score += max(0, 120.0 - rank_pos * 20.0)
            ranked.append({**c, "_rank_score": score, "_idx": idx})
        ranked.sort(key=lambda x: x["_rank_score"], reverse=True)
        return ranked[:top_k]

    def find_target_stage_after_entry(
        self,
        target_stage: str,
        max_swipes: int | None = None,
        pattern_only: bool = False,
    ) -> bool:
        """Find the full stage code on the map, swiping within its chapter as needed."""
        target_norm = self.normalize_stage_text(target_stage)
        pattern_stem = self.stage_pattern_stem(target_norm)
        target_tail_match = re.search(r"-(\d+)$", target_norm)
        target_tail_num = int(target_tail_match.group(1)) if target_tail_match else None
        search = (
            ActivityMapSearch()
            if getattr(self, "stageType", None) == "ACTIVITY" and not pattern_only
            else None
        )
        if max_swipes is None:
            max_swipes = search.max_swipes if search else 6
        for swipe_idx in range(max_swipes + 1):
            self.wait_for_scene_stable(timeout_seconds=3, interval_seconds=0.2)
            labels = read_map_stage_labels(self.recog.img)
            points = [point for code, point in labels if code == target_norm]
            if len(points) == 1:
                self.tap_map_stage(points[0], target_norm, "字模")
                return True

            candidates = self.collect_terminal_ocr_candidates(save_shot=False)
            texts = [c["text"] for c in candidates]
            logger.debug(
                "关卡定位: target=%s swipe_round=%s/%s pattern_only=%s ocr_count=%s sample=%s",
                target_stage,
                swipe_idx,
                max_swipes,
                pattern_only,
                len(texts),
                texts[:20],
            )
            matches = [
                c
                for c in candidates
                if self.normalize_stage_text(c["text"]) == target_norm
            ]
            if not points and len(matches) == 1:
                point = matches[0]["center"]
                # A word over a plate already decoded as another code cannot identify the target.
                if not any(
                    abs(point[0] - x) < 95 and abs(point[1] - y) < 22
                    for _, (x, y) in labels
                ):
                    self.tap_map_stage(point, matches[0]["text"], "OCR")
                    return True

            def in_chapter(text):
                return (
                    self.is_stage_code(text)
                    and self.stage_pattern_stem(text) == pattern_stem
                )

            chapter = [(code, point) for code, point in labels if in_chapter(code)]
            if not chapter:
                chapter = [
                    (self.normalize_stage_text(c["text"]), c["center"])
                    for c in candidates
                    if in_chapter(c["text"])
                ]
            if not chapter:
                logger.debug("当前页面未识别到同 pattern 关卡，停止继续滑动")
                return False

            if pattern_only:
                self.nav_route_success = True
                if self.nav_steps:
                    payload = self.nav_steps[-1].setdefault("payload", {})
                    payload["success"] = True
                if not self._suppress_nav_recording:
                    self.persist_nav_steps()
                logger.debug(
                    f"命中同 pattern 页面，导航成功（pattern_only）：{target_stage}"
                )
                return True

            if swipe_idx == max_swipes:
                break
            numbers = [
                int(tail)
                for code, _ in chapter
                if (tail := code.rsplit("-", 1)[1]).isdigit()
            ]
            direction = -1
            near_target = False
            if target_tail_num is not None and numbers:
                low, high = min(numbers), max(numbers)
                if target_tail_num <= (low + high) / 2:
                    direction = 1
                near_target = low - 1 <= target_tail_num <= high + 1

            dx = (
                search.next_swipe(chapter, direction, near_target)
                if search
                else direction * 800
            )
            if dx is None:
                logger.debug("已扫至活动地图另一端，未找到 %s", target_norm)
                break
            logger.debug(
                "地图选关 %s 第 %s 次滑动 dx=%s 附近=%s 反向扫图=%s 连续未移动=%s",
                target_norm,
                swipe_idx + 1,
                dx,
                near_target,
                search.sweeping if search else False,
                search.stationary if search else 0,
            )
            swipe_start = (500 if dx > 0 else 1400, 540)
            swipe_vector = (dx, 0)
            self.swipe_noinertia(swipe_start, swipe_vector)
            self.record_nav_step("swipe", start=swipe_start, vector=swipe_vector)
        logger.debug(
            "关卡定位失败: target=%s max_swipes=%s pattern_only=%s",
            target_stage,
            max_swipes,
            pattern_only,
        )
        return False

    def tap_map_stage(self, point, text, method):
        self.tap(point, interval=0.2)
        self.record_nav_step("tap", pos=point, text=text, success=True)
        self.nav_route_success = True
        logger.debug("%s 命中地图关号 %s，点击 %s", method, text, point)
        if not self._suppress_nav_recording:
            self.persist_nav_steps()

    def record_nav_step(self, action: str, **payload):
        if self._suppress_nav_recording:
            return
        self.nav_steps.append({"action": action, "payload": payload})

    def stage_pattern_key(self, stage_name: str) -> str | None:
        if not self.is_stage_code(stage_name):
            return None
        return f"{self.stage_pattern_stem(stage_name)}*"

    def load_nav_steps_data(self) -> dict:
        """本机用户自学文件（nav_trie_steps.json）——persist_nav_steps 只写这儿。

        与官方层分开存，互不覆盖。
        """
        return load_nav_file(Path(__rootdir__) / "data" / "nav_trie_steps.json")

    def load_official_nav_steps(self) -> dict:
        """读取随程序发布的官方导航步骤；本地自学步骤单独保存。"""
        path = Path(__rootdir__) / "data" / "nav_steps.json"
        if not path.is_file():
            return empty_nav_steps()
        return load_nav_file(path)

    def load_merged_nav_steps(self) -> dict:
        """官方打底 + 本机优先的合并视图（回放用）。"""
        return merge_nav_steps(
            self.load_official_nav_steps(), self.load_nav_steps_data()
        )

    def get_replay_steps(self) -> list[dict]:
        data = self.load_merged_nav_steps()
        pattern_key = self.stage_pattern_key(self.name)
        steps = select_replay_steps(data, self.name, pattern_key)
        if steps:
            logger.debug(
                f"命中导航步骤（官方+本机合并）: {self.name} steps={len(steps)}"
            )
        return steps

    def try_replay_nav_steps(self) -> bool:
        if not self.back_to_terminal_main():
            logger.debug("历史回放失败：无法回到终端主界面")
            return False
        steps = self.get_replay_steps()
        if not steps:
            return False
        logger.debug(f"开始回放历史步骤 count={len(steps)}")
        for idx, step in enumerate(steps, start=1):
            action = step.get("action")
            payload = step.get("payload", {}) or {}
            logger.debug(
                "回放历史步骤[%s/%s]: action=%s payload=%s",
                idx,
                len(steps),
                action,
                payload,
            )
            if action == "tap":
                pos = payload.get("pos")
                if not isinstance(pos, (list, tuple)) or len(pos) != 2:
                    continue
                self.tap((int(pos[0]), int(pos[1])), interval=0.2)
                self.wait_for_scene_stable(timeout_seconds=5, interval_seconds=0.2)
            elif action == "swipe":
                start = payload.get("start")
                vector = payload.get("vector")
                if (
                    not isinstance(start, (list, tuple))
                    or len(start) != 2
                    or not isinstance(vector, (list, tuple))
                    or len(vector) != 2
                ):
                    continue
                self.swipe_noinertia(
                    (int(start[0]), int(start[1])),
                    (int(vector[0]), int(vector[1])),
                )
                self.wait_for_scene_stable(timeout_seconds=5, interval_seconds=0.2)
            # Verify target after each step; return immediately on success.
            # 验证期间的定位滑动不该混入录制结果（路由只到同 pattern 页面，
            # 具体关卡定位由 find_target_stage_after_entry 运行时完成），临时压制录制。
            prev_suppress = self._suppress_nav_recording
            self._suppress_nav_recording = True
            try:
                if self.is_stage_code(self.name) and self.find_target_stage_after_entry(
                    self.name, max_swipes=3, pattern_only=True
                ):
                    return True
            finally:
                self._suppress_nav_recording = prev_suppress
        if self.is_stage_code(self.name):
            prev_suppress = self._suppress_nav_recording
            self._suppress_nav_recording = True
            try:
                ok = self.find_target_stage_after_entry(
                    self.name, max_swipes=6, pattern_only=True
                )
            finally:
                self._suppress_nav_recording = prev_suppress
            return ok
        return False

    def persist_nav_steps(self):
        if not self.nav_route_success:
            logger.debug(
                "导航步骤未到达最终目标（success=false），不写入 nav_trie_steps.json"
            )
            return
        path = Path(__rootdir__) / "data" / "nav_trie_steps.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = self.load_nav_steps_data()
        raw["stages"][self.name] = {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "stage_type": self.stageType,
            "success": True,
            "steps": self.nav_steps,
        }
        pattern_key = self.stage_pattern_key(self.name)
        if pattern_key and self.nav_steps:
            raw["patterns"][pattern_key] = {
                "updated_at": datetime.now().isoformat(timespec="seconds"),
                "stage_type": self.stageType,
                "source_stage": self.name,
                "success": True,
                "steps": self.nav_steps,
            }
        path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        logger.debug(f"导航步骤已写入: {path}")

    def auto_generate_nav_trie_steps(
        self,
        stage_types: set[str] | None = None,
        limit: int | None = None,
    ) -> dict:
        """
        批量尝试为关卡生成导航步骤并写入 nav_trie_steps.json。
        """
        if stage_types is None:
            stage_types = {"DAILY", "ACTIVITY", "MAIN"}
        summary = {"ok": [], "failed": []}
        count = 0
        for rec in stage_data_full:
            stage_id = rec.get("id")
            stage_type = rec.get("stageType")
            if not stage_id or stage_type not in stage_types:
                continue
            if limit is not None and count >= limit:
                break
            count += 1
            try:
                logger.debug(
                    f"[AUTO] build nav steps stage={stage_id} type={stage_type}"
                )
                ok = self.run(stage_id)
                if ok:
                    summary["ok"].append(stage_id)
                else:
                    summary["failed"].append(
                        {"stage": stage_id, "reason": "navigation failed"}
                    )
            except Exception as e:
                summary["failed"].append({"stage": stage_id, "reason": str(e)})
        logger.debug(
            f"[AUTO] done ok={len(summary['ok'])} failed={len(summary['failed'])}"
        )
        return summary
