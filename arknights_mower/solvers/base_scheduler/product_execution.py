import copy
import math
import re
from contextlib import nullcontext
from datetime import datetime, timedelta
from uuid import uuid4

import numpy as np

from arknights_mower.solvers.base_scheduler.arrangement import (
    ProductSwitchDeferred,
    ProductSwitchFailed,
    ProductSwitchPriorityDeferred,
)
from arknights_mower.utils import config
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.image import cropimg
from arknights_mower.utils.log import log_parent_context, logger
from arknights_mower.utils.manufacture_product import (
    DRONE_SECONDS,
    MANUFACTURE_PRODUCTS,
    TRADE_PRODUCTS,
    current_unit_remaining,
    drone_plan,
    parse_product_task_meta,
    product_switch_seconds,
)
from arknights_mower.utils.product_recognition import manufacture_detail_pause_state
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.scheduler_task import SchedulerTask, estimate_task_duration
from arknights_mower.utils.task_presentation import facility_label


class ProductExecutionMixin:
    """核对生产站产物与剩余时间，按批次执行产物切换并确认结果。"""

    def _tap_product_point(self, point, interval=0.5):
        x, y = point
        self.tap(
            (self.recog.w * x // 1920, self.recog.h * y // 1080),
            interval=interval,
        )

    def _wait_product_resource(self, resource, *, present=True, retries=8):
        for _ in range(retries):
            found = self.find(resource)
            if bool(found) == present:
                return found
            self.sleep(0.5)
            self.recog.update()
        state = "出现" if present else "消失"
        raise RecognizeError(f"等待 {resource} {state}超时")

    def _confirm_drone_count(self, count: int):
        """在已打开的加速面板中精确选择无人机数量并确认。"""
        if count <= 0:
            return
        for _ in range(count):
            self._tap_product_point((1320, 502), interval=0.1)
        self._tap_product_point((1440, 864), interval=0.5)
        if self.scene() in self.waiting_scene:
            if not self.waiting_solver():
                raise RecognizeError("无人机加速确认后界面未恢复")

    def _select_manufacture_product(
        self, target_product: str, confirm_after: datetime | None = None
    ):
        product = MANUFACTURE_PRODUCTS[target_product]
        self._select_manufacture_recipe(product, confirm_after=confirm_after)

    def _select_manufacture_recipe(self, product, *, confirm_after=None, count=None):
        """复用制造配方与双确认流程；双芯片只下达已核算的份数。"""
        self._tap_product_point((1680, 500))
        self._wait_product_resource("manufacture_product_select")
        self._tap_product_point(product.category)
        self._tap_product_point(product.recipe)
        self._wait_product_resource("manufacture_product_change_confirm")
        if count is not None:
            if not 1 <= count <= 99:
                raise ValueError("双芯片制造份数无效")
            for _ in range(count - 1):
                self._tap_product_point((1300, 305), interval=0.2)
            self.recog.update()
            selected = self._read_manufacture_queue_count()
            if selected != count:
                raise RecognizeError(
                    f"双芯片制造份数未确认：期望{count}，读到{selected or '未知'}"
                )
        self._tap_product_point((1425, 895))
        self._wait_product_resource("manufacture_product_change_confirm", present=False)

        # 更换配方还会二次确认取消旧制造计划。
        self._wait_product_resource("manufacture_product_cancel_confirm")
        if confirm_after is not None:
            remaining = (confirm_after - self._scheduler_now()).total_seconds()
            if remaining > 0:
                logger.info("在制造计划取消确认页等待%.1f秒后确认", remaining)
                if count is None:
                    self.sleep(remaining)
                else:
                    while remaining > 0:
                        if self.find_next_task(self._scheduler_now()) is not None:
                            raise ProductSwitchDeferred(
                                "双芯片切产物让出到期任务", ready_at=confirm_after
                            )
                        self.sleep(min(remaining, 1))
                        remaining = (
                            confirm_after - self._scheduler_now()
                        ).total_seconds()
                self.recog.update()
                self._wait_product_resource("manufacture_product_cancel_confirm")
        self._tap_product_point((1440, 742))
        self._wait_product_resource("manufacture_product_cancel_confirm", present=False)

        if count is None:
            self._fill_manufacture_queue(
                material_limited=product.name.startswith("源石碎片")
            )

    def _fill_manufacture_queue(self, *, material_limited=False):
        # 新配方默认只排一份；MAX 和数量确认都需要画面读数验证。
        for attempt in range(3):
            try:
                self.recog.update()
                self._tap_product_point((1450, 305), interval=1)
                selected_count = self._read_manufacture_queue_count()
                minimum_count = 2 if material_limited else 99
                if selected_count < minimum_count:
                    raise RecognizeError(
                        f"MAX 后生产份数为{selected_count}，期望至少{minimum_count}"
                    )
                if self.find("manufacture_product_change_confirm"):
                    self._wait_product_resource("manufacture_product_change_confirm")
                    self._tap_product_point((1425, 895))
                    self._wait_product_resource(
                        "manufacture_product_change_confirm", present=False
                    )
                self.recog.update()
                actual_count = self._read_manufacture_queue_count()
                if actual_count != selected_count:
                    raise RecognizeError(
                        f"确认后生产份数为{actual_count}，期望{selected_count}"
                    )
                logger.info("制造站 MAX 补货验证通过：生产份数=%d", actual_count)
                return
            except RecognizeError as error:
                logger.warning("制造站生产份数验证第%d次失败：%s", attempt + 1, error)
                if attempt < 2:
                    self.sleep(0.5)
        raise RecognizeError("制造站生产份数验证失败，未确认 MAX 补货生效")

    def _read_manufacture_queue_count(self) -> int:
        from arknights_mower.utils.manufacture_digits import read_manufacture_quantity

        scope = (
            (self.recog.w * 1280 // 1920, self.recog.h * 450 // 1080),
            (self.recog.w * 1415 // 1920, self.recog.h * 530 // 1080),
        )
        minimum_digits = 1
        if (self.recog.w, self.recog.h) == (1920, 1080) and isinstance(
            frame := getattr(self.recog, "img", None), np.ndarray
        ):
            count, complete = read_manufacture_quantity(cropimg(frame, scope))
            if count is not None:
                return count
            if not complete:
                raise RecognizeError("无法识别制造站生产份数：数字布局不完整")
            minimum_digits = 2
        text = self._product_ocr_text(scope)
        digits = re.sub(r"[^0-9]", "", text)
        if minimum_digits <= len(digits) <= 2:
            return int(digits)
        raise RecognizeError(f"无法识别制造站生产份数：{text or 'OCR 无结果'}")

    def _open_manufacture_product_detail(self, room: str):
        self.scene_graph_navigation(Scene.INFRA_MAIN)
        self.enter_room(room)
        self._wait_drone_interface(
            interval=3, accelerate_template="manufacture_accelerate"
        )

    def _read_manufacture_total_seconds(self) -> int:
        hours, minutes, seconds = self.digit_reader.识别制造加速总剩余时间(
            self.recog.gray, self.recog.h, self.recog.w
        )
        return hours * 3600 + minutes * 60 + seconds

    def _read_manufacture_adjusted_total_seconds(self) -> int:
        """读取制造站产品卡上计入生产力加成的总剩余时间。"""
        from arknights_mower.utils.manufacture_digits import (
            read_manufacture_adjusted_clock,
        )

        scope = (
            (self.recog.w * 1580 // 1920, self.recog.h * 615 // 1080),
            (self.recog.w * 1790 // 1920, self.recog.h * 680 // 1080),
        )
        hour_digits = None
        if (self.recog.w, self.recog.h) == (1920, 1080) and isinstance(
            frame := getattr(self.recog, "img", None), np.ndarray
        ):
            clock, hour_digits = read_manufacture_adjusted_clock(cropimg(frame, scope))
            if clock is not None:
                return self._time_seconds(clock)
            if hour_digits is None:
                raise RecognizeError("无法识别制造站实际剩余时间：数字布局不完整")
        text = self._product_ocr_text(scope).replace("：", ":")
        match = re.search(
            r"(?<![0-9])([0-9]{1,3}):([0-9]{2}):([0-9]{2})(?![0-9])", text
        )
        if not match or (hour_digits is not None and len(match[1]) != hour_digits):
            raise RecognizeError(f"无法识别制造站实际剩余时间：{text}")
        hours, minutes, seconds = map(int, match.groups())
        if minutes >= 60 or seconds >= 60:
            raise RecognizeError(f"制造站实际剩余时间无效：{text}")
        return hours * 3600 + minutes * 60 + seconds

    def _read_manufacture_speed(self) -> float:
        """从制造站页面的生产力一栏读取 1 + 干员加成。"""
        scope = (
            (self.recog.w * 1130 // 1920, self.recog.h * 940 // 1080),
            (self.recog.w * 1380 // 1920, self.recog.h * 1000 // 1080),
        )
        text = self._product_ocr_text(scope).replace("−", "-").replace("－", "-")
        expression = re.match(r"1(?:[+-]\d+(?:\.\d+)?)*", text)
        if expression is None:
            raise RecognizeError(f"无法识别制造站生产力：{text}")
        speed = 1 + sum(
            float(value)
            for value in re.findall(r"[+-]\d+(?:\.\d+)?", expression.group())
        )
        if not 0.1 <= speed <= 10:
            raise RecognizeError(f"制造站生产力无效：{text}")
        return speed

    def _product_switch_drone_plan(self, remaining: int, unit: int, max_loss: int):
        count, wait = drone_plan(remaining, unit, max_loss)
        limit = getattr(
            getattr(config.conf, "product_switching", None),
            "max_drones_per_switch",
            0,
        )
        if limit and count > limit:
            count = limit
            wait = max(0, remaining - count * DRONE_SECONDS)
        return count, wait

    def _require_manufacture_acceleration(self, room):
        frame = getattr(getattr(self, "recog", None), "img", None)
        if manufacture_detail_pause_state(frame) is True:
            raise RecognizeError(
                f"{self.translate_room(room)}制造暂停，无法加速当前制造队列"
            )

    def _survey_manufacture_switch(
        self, room: str, target_product: str, *, growth_chip=False
    ) -> dict:
        """只读取一个制造站，为批量计划收集快照，不消耗无人机。"""
        self._open_manufacture_product_detail(room)
        current_product = self.read_manufacture_product()
        self._cache_facility_state(room, "manufacture", current_product)
        if not growth_chip:
            self._start_product_switch_log(room, target_product, current_product)
        observation = {
            "room": room,
            "facility": "manufacture",
            "target_product": target_product,
            "current_product": current_product,
            "needs_switch": current_product != target_product,
            **({"growth_chip": True} if growth_chip else {}),
        }
        if not observation["needs_switch"]:
            return observation

        self._require_manufacture_acceleration(room)
        observation["available_drones"] = self.digit_reader.get_drone(
            self.recog.gray, self.recog.h, self.recog.w
        )
        if self._manufacture_is_idle():
            observation.update(
                total_seconds=0,
                current_remaining=0,
                drone_count=0,
                wait_seconds=0,
            )
            logger.info(f"{self.translate_room(room)}当前空闲，无需使用无人机")
            return observation
        rate = 1.0
        adjusted_total = None
        rate = None
        try:
            rate = self._read_manufacture_speed()
        except MowerExit:
            raise
        except Exception as e:
            logger.warning("读取制造站生产力失败：%s，尝试用页面倒计时估算", e)
            try:
                adjusted_total = self._read_manufacture_adjusted_total_seconds()
                adjusted_at = self._scheduler_now()
            except MowerExit:
                raise
            except Exception as timer_error:
                logger.warning("读取制造站实际倒计时失败：%s", timer_error)
        self._tap_drone_accelerate("manufacture_accelerate", "all_in")
        total_seconds = self._read_manufacture_total_seconds()
        self._tap_product_point((480, 864))
        if rate is None and adjusted_total:
            adjusted_now = max(
                1,
                adjusted_total - (self._scheduler_now() - adjusted_at).total_seconds(),
            )
            rate = total_seconds / adjusted_now
        rate_observed = rate is not None and 0.1 <= rate <= 10
        if not rate_observed:
            logger.warning("制造速度估算异常，使用基础速度")
            rate = 1.0
        unit_seconds = MANUFACTURE_PRODUCTS[current_product].unit_seconds
        setting = getattr(config.conf, "product_switching", None)
        max_loss_seconds = (
            getattr(setting, "drone_loss_seconds", 30)
            if getattr(setting, "grandet_mode", True)
            else DRONE_SECONDS
        )
        if growth_chip:
            max_loss_seconds = 30
        drone_count, wait_seconds = self._product_switch_drone_plan(
            total_seconds, unit_seconds, max_loss_seconds
        )
        natural_only = (
            not growth_chip
            and (getattr(setting, "grandet_mode", True))
            and not getattr(setting, "use_drones_when_leaving_orirock", True)
            and current_product in {"orirock", "orirock_device"}
            and target_product not in {"orirock", "orirock_device"}
        )
        if natural_only:
            logger.info(
                "%s切出源石碎片按设置等待当前一份自然完成，不使用无人机",
                self.translate_room(room),
            )
            drone_count = 0
        observation.update(
            total_seconds=total_seconds,
            current_remaining=current_unit_remaining(total_seconds, unit_seconds),
            drone_count=drone_count,
            wait_seconds=wait_seconds,
            production_rate=rate,
            production_rate_observed=rate_observed,
            observed_at=self._scheduler_now(),
            natural_only=natural_only,
        )
        logger.info(
            f"{self.translate_room(room)}计划：使用{drone_count}架无人机，"
            f"余下至多等待{wait_seconds}秒"
        )
        return observation

    @staticmethod
    def _product_switch_entry_lead_seconds():
        """只在当前份即将完成时进入确认页，保留短暂界面等待。"""
        return 3

    def _estimate_product_switch_ready_at(self, observations, available):
        """基础剩余量按页面生产速度减少，同时估算无人机恢复。"""
        if not observations or any(
            not item.get("production_rate_observed", True)
            or not 0.1 <= item.get("production_rate", 0) <= 10
            or not isinstance(item.get("observed_at"), datetime)
            or "current_remaining" not in item
            for item in observations
        ):
            return None
        observed_at = max(item["observed_at"] for item in observations)
        setting = getattr(config.conf, "product_switching", None)
        max_loss = (
            getattr(setting, "drone_loss_seconds", 30)
            if getattr(setting, "grandet_mode", True)
            else DRONE_SECONDS
        )

        def required_after(seconds):
            required = 0
            for item in observations:
                remaining = max(
                    0,
                    math.ceil(
                        item["current_remaining"]
                        - item["production_rate"]
                        * (
                            seconds
                            + (observed_at - item["observed_at"]).total_seconds()
                        )
                    ),
                )
                unit = MANUFACTURE_PRODUCTS[item["current_product"]].unit_seconds
                required += self._product_switch_drone_plan(remaining, unit, max_loss)[
                    0
                ]
            return required

        high = max(
            math.ceil(item["current_remaining"] / item["production_rate"])
            for item in observations
        )
        low = 0
        while low < high:
            middle = (low + high) // 2
            # 充能加成、当前一架的部分进度只会使实际可用时间更早。
            if required_after(middle) <= available + middle // 360:
                high = middle
            else:
                low = middle + 1
        logger.debug(
            "切产物实测制造速率：%s",
            [round(item.get("production_rate", 1.0), 2) for item in observations],
        )
        ready_at = observed_at + timedelta(seconds=low)
        seconds = max(0, math.ceil((ready_at - self._scheduler_now()).total_seconds()))
        if len(observations) == 1:
            efficiency = f"{observations[0]['production_rate'] * 100:g}%"
            detail = (
                f"无人机数量不足，当前生产效率为 {efficiency}，"
                f"预计 {seconds} 秒后可满足加速计划"
            )
        else:
            detail = f"无人机数量不足，预计 {seconds} 秒后可满足整批加速计划"
        for observation in observations:
            self._update_product_switch_log(observation.get("room"), "waiting", detail)
        return ready_at

    def _retain_manufacture_switch_progress(
        self, task, observation, before_arrangement
    ):
        """重试沿用原当前份的队列边界，换班前由实际换班任务持有。"""
        owner = (getattr(self, "task", None) or task) if before_arrangement else task
        progress = getattr(owner, "product_switch_progress", {})
        owner.product_switch_progress = progress
        room = observation["room"]
        if not observation["needs_switch"]:
            progress.pop(room, None)
            return observation
        if not all(
            key in observation
            for key in ("total_seconds", "current_remaining", "current_product")
        ):
            return observation
        op_data = getattr(self, "op_data", None)
        plan = getattr(op_data, "plan", {})
        operators = getattr(op_data, "operators", {})
        signature = (
            observation["facility"],
            observation["current_product"],
            observation["target_product"],
            tuple(
                (slot.agent, slot.facility)
                for slot in (plan.get(room, ()) if isinstance(plan, dict) else ())
            ),
            tuple(
                sorted(
                    (name, operator.current_index)
                    for name, operator in (
                        operators.items() if isinstance(operators, dict) else ()
                    )
                    if operator.current_room == room
                )
            ),
        )
        state = progress.get(room)
        if state is None or state["signature"] != signature:
            state = {
                "signature": signature,
                "boundary_total": observation["total_seconds"]
                - observation["current_remaining"],
            }
            progress[room] = state
        remaining = max(0, observation["total_seconds"] - state["boundary_total"])
        observation["current_remaining"] = remaining
        observation["switch_progress"] = state
        if remaining == 0:
            state.setdefault(
                "completed_at", observation.get("observed_at", self._scheduler_now())
            )
        if state.get("accelerated") or remaining == 0:
            observation.update(natural_only=True, drone_count=0, wait_seconds=0)
        elif not observation.get("natural_only", False):
            setting = config.conf.product_switching
            max_loss = (
                getattr(setting, "drone_loss_seconds", 30)
                if getattr(setting, "grandet_mode", True)
                else DRONE_SECONDS
            )
            observation["drone_count"], observation["wait_seconds"] = (
                self._product_switch_drone_plan(
                    remaining,
                    MANUFACTURE_PRODUCTS[observation["current_product"]].unit_seconds,
                    max_loss,
                )
            )
        return observation

    def _execute_manufacture_acceleration(self, observation: dict) -> int:
        """按快照复核当前份进度，只允许把计划中的无人机数向下修正。"""
        self._open_manufacture_product_detail(observation["room"])
        current_product = self.read_manufacture_product()
        if current_product == observation["target_product"]:
            return 0
        if current_product != observation["current_product"]:
            raise RecognizeError(
                f"{self.translate_room(observation['room'])}产物在规划期间发生变化"
            )

        self._require_manufacture_acceleration(observation["room"])
        if self._manufacture_is_idle():
            logger.info(
                f"{self.translate_room(observation['room'])}当前空闲，直接切换产物"
            )
            return 0

        available_drones = self.digit_reader.get_drone(
            self.recog.gray, self.recog.h, self.recog.w
        )
        self._tap_drone_accelerate("manufacture_accelerate", "all_in")
        current_total = self._read_manufacture_total_seconds()
        progressed = max(0, observation["total_seconds"] - current_total)
        remaining = max(0, observation["current_remaining"] - progressed)
        setting = getattr(config.conf, "product_switching", None)
        max_loss_seconds = (
            getattr(setting, "drone_loss_seconds", 30)
            if getattr(setting, "grandet_mode", True)
            else DRONE_SECONDS
        )
        if observation.get("growth_chip"):
            max_loss_seconds = 30
        unit_seconds = MANUFACTURE_PRODUCTS[current_product].unit_seconds
        drone_count, wait_seconds = self._product_switch_drone_plan(
            remaining, unit_seconds, max_loss_seconds
        )
        drone_count = min(drone_count, observation["drone_count"])
        wait_seconds = max(0, remaining - drone_count * DRONE_SECONDS)
        observed_at = self._scheduler_now()
        if available_drones < drone_count:
            self._tap_product_point((480, 864))
            observation.update(
                total_seconds=current_total,
                current_remaining=remaining,
                drone_count=drone_count,
                available_drones=available_drones,
                observed_at=observed_at,
            )
            raise ProductSwitchDeferred(
                f"无人机不足：需要{drone_count}架，当前{available_drones}架",
                ready_at=self._estimate_product_switch_ready_at(
                    [observation], available_drones
                ),
                rooms=[observation["room"]],
            )
        if wait_seconds:
            rate = observation.get("production_rate")
            timing_observed = (
                observation.get("production_rate_observed", True)
                and rate is not None
                and 0.1 <= rate <= 10
            )
            if not timing_observed:
                self._tap_product_point((480, 864))
                raise ProductSwitchDeferred(
                    f"{self.translate_room(observation['room'])}缺少有效生产倒计时，"
                    "等待新的制造站观测",
                    rooms=[observation["room"]],
                )
        # 加速后记录同一份产物的剩余量，中断恢复仍沿用原当前份。
        if drone_count:
            self._confirm_drone_count(drone_count)
        else:
            self._tap_product_point((480, 864))
        observation["remaining_after_acceleration"] = max(
            0, remaining - drone_count * DRONE_SECONDS
        )
        observation["accelerated_at"] = self._scheduler_now()
        if "switch_progress" in observation:
            observation["switch_progress"]["accelerated"] = True
            if observation["remaining_after_acceleration"] == 0:
                observation["switch_progress"].setdefault(
                    "completed_at", observation["accelerated_at"]
                )
        logger.info(
            f"{self.translate_room(observation['room'])}执行计划："
            f"使用{drone_count}架无人机，余下至多等待{wait_seconds}秒"
        )
        return wait_seconds

    def _change_manufacture_product(self, observation: dict, direct=False):
        self._open_manufacture_product_detail(observation["room"])
        current_product = self.read_manufacture_product()
        self._cache_facility_state(observation["room"], "manufacture", current_product)
        self._start_product_switch_log(
            observation["room"], observation["target_product"], current_product
        )
        if current_product == observation["target_product"]:
            self._fill_manufacture_queue(
                material_limited=current_product in {"orirock", "orirock_device"}
            )
            self._update_product_switch_log(observation["room"], "completed")
            return
        self._require_manufacture_acceleration(observation["room"])
        confirm_after = None
        if not direct and not self._manufacture_is_idle():
            state = observation.get("switch_progress")
            remaining_base = None
            if "accelerated_at" not in observation or state is not None:
                self._tap_drone_accelerate("manufacture_accelerate", "all_in")
                current_total = self._read_manufacture_total_seconds()
                self._tap_product_point((480, 864))
                boundary = (
                    state["boundary_total"]
                    if state is not None
                    else observation["total_seconds"] - observation["current_remaining"]
                )
                remaining_base = max(0, current_total - boundary)
            elif observation["remaining_after_acceleration"] == 0:
                remaining_base = 0
            if remaining_base == 0:
                completed_at = (
                    state.setdefault("completed_at", self._scheduler_now())
                    if state is not None
                    else observation.get("accelerated_at", self._scheduler_now())
                )
            else:
                try:
                    rate = self._read_manufacture_speed()
                except MowerExit:
                    raise
                except Exception as e:
                    logger.warning("切换前重读生产力失败：%s，使用巡检值", e)
                    rate = (
                        observation.get("production_rate")
                        if observation.get("production_rate_observed", True)
                        else None
                    )
                if rate is None or not 0.1 <= rate <= 10:
                    raise ProductSwitchDeferred(
                        f"{self.translate_room(observation['room'])}缺少有效生产速度，"
                        "等待新的制造站观测",
                        rooms=[observation["room"]],
                    )
                if "accelerated_at" in observation:
                    conservative_rate = (
                        min(rate, observation["production_rate"])
                        if observation.get("production_rate_observed", True)
                        and observation.get("production_rate") is not None
                        else rate
                    )
                    completed_at = observation["accelerated_at"] + timedelta(
                        seconds=observation["remaining_after_acceleration"]
                        / conservative_rate
                    )
                else:
                    completed_at = self._scheduler_now() + timedelta(
                        seconds=remaining_base / rate
                    )
            setting = config.conf.product_switching
            buffer_seconds = (
                getattr(setting, "waiting_seconds", 2)
                if getattr(setting, "grandet_mode", True)
                else 0
            )
            confirm_after = completed_at + timedelta(seconds=buffer_seconds)
            wait_seconds = max(
                0, math.ceil((confirm_after - self._scheduler_now()).total_seconds())
            )
            lead = self._product_switch_entry_lead_seconds()
            if wait_seconds > lead and not getattr(
                self, "_product_batch_active", False
            ):
                raise ProductSwitchDeferred(
                    f"{self.translate_room(observation['room'])}当前一份尚需约"
                    f"{wait_seconds}秒，稍后进入切换确认页",
                    ready_at=confirm_after - timedelta(seconds=lead),
                    rooms=[observation["room"]],
                    log_reason="production"
                    if completed_at > self._scheduler_now()
                    else "confirmation",
                )
        self._select_manufacture_product(
            observation["target_product"], confirm_after=confirm_after
        )
        self.recog.update()
        final_product = self.read_manufacture_product()
        self._cache_facility_state(observation["room"], "manufacture", final_product)
        if final_product != observation["target_product"]:
            raise RecognizeError(
                f"制造站产物切换校验失败：期望"
                f"{MANUFACTURE_PRODUCTS[observation['target_product']].name}，"
                f"实际{MANUFACTURE_PRODUCTS[final_product].name}"
            )
        self._update_product_switch_log(observation["room"], "completed")

    def _open_trade_product_detail(self, room: str):
        self.scene_graph_navigation(Scene.INFRA_MAIN)
        self.enter_room(room)
        self._wait_drone_interface(
            interval=3,
            accelerate_template="bill_accelerate",
            page_template="order_label",
        )

    def _close_trade_product_select(self):
        # 订单类型点击后立即生效，但选择弹窗不会自行关闭。
        self._tap_product_point((1600, 200))
        self._wait_product_resource("trade_strategy_select", present=False)

    def _survey_trade_switch(self, room: str, target_product: str) -> dict:
        self._open_trade_product_detail(room)
        fixed = self._fixed_trade_product(room)
        current_product, switchable = (
            (fixed, False) if fixed else self._read_trade_product_card()
        )
        self._cache_facility_state(room, "trade", current_product)
        self._start_product_switch_log(room, target_product, current_product)
        return {
            "room": room,
            "facility": "trade",
            "target_product": target_product,
            "current_product": current_product,
            "needs_switch": current_product != target_product,
            "switchable": switchable,
        }

    def _change_trade_product(self, observation: dict):
        self._open_trade_product_detail(observation["room"])
        fixed = self._fixed_trade_product(observation["room"])
        current_product, switchable = (
            (fixed, False) if fixed else self._read_trade_product_card()
        )
        self._cache_facility_state(observation["room"], "trade", current_product)
        self._start_product_switch_log(
            observation["room"], observation["target_product"], current_product
        )
        if current_product == observation["target_product"]:
            self._update_product_switch_log(observation["room"], "completed")
            return
        if not switchable:
            if observation["target_product"] == "lmd":
                return
            message = (
                f"{self.translate_room(observation['room'])}实际贸易站未达到3级，"
                "无法切换至开采协力；请检查排班表设施等级与订单类型"
            )
            logger.error(message)
            raise ProductSwitchFailed(message, [observation["room"]])
        self._tap_product_point((1580, 955))
        self._wait_product_resource("trade_strategy_select")
        self._tap_product_point(TRADE_PRODUCTS[observation["target_product"]].option)
        self._close_trade_product_select()
        self.recog.update()
        final_product, _ = self._read_trade_product_card()
        self._cache_facility_state(observation["room"], "trade", final_product)
        if final_product != observation["target_product"]:
            raise RecognizeError(
                f"贸易站订单切换校验失败：期望"
                f"{TRADE_PRODUCTS[observation['target_product']].strategy_name}，"
                f"实际{TRADE_PRODUCTS[final_product].strategy_name}"
            )
        self._update_product_switch_log(observation["room"], "completed")

    def _admit_product_switch_batch(
        self,
        tasks,
        before_arrangement,
        observations=(),
        direct_rooms=(),
    ):
        """读数前和消耗无人机前复核整批窗口，已开始的批次不让出调度。"""
        if not tasks:
            return
        seconds = product_switch_seconds(len(tasks))
        if not observations:
            seconds = max(
                seconds,
                max(
                    getattr(task, "product_switch_budget_seconds", 0) for task in tasks
                ),
            )
        if observations:
            now = self._scheduler_now()
            waits = 0
            setting = config.conf.product_switching
            buffer_seconds = setting.waiting_seconds if setting.grandet_mode else 0
            for item in observations:
                if (
                    item["facility"] != "manufacture"
                    or not item["needs_switch"]
                    or item["room"] in direct_rooms
                ):
                    continue
                remaining = max(
                    0,
                    item["current_remaining"]
                    - item.get("drone_count", 0) * DRONE_SECONDS
                    if "current_remaining" in item
                    else item.get("wait_seconds", 0),
                )
                rate = item.get("production_rate", 1.0)
                if (
                    not item.get("production_rate_observed", True)
                    or rate is None
                    or not 0.1 <= rate <= 10
                ):
                    continue
                elapsed = max(0, (now - item.get("observed_at", now)).total_seconds())
                completed_at = item.get("switch_progress", {}).get("completed_at")
                if completed_at is not None:
                    waits += max(
                        0, (completed_at - now).total_seconds() + buffer_seconds
                    )
                else:
                    waits += max(0, remaining / rate - elapsed + buffer_seconds)
            # 常规预算包含每站一分钟等待；长于该值时使用实测等待加操作时间。
            seconds = max(seconds, 60 + 60 * len(tasks) + math.ceil(waits))
        current = getattr(self, "task", None)
        for task in tasks:
            task.product_switch_budget_seconds = seconds
        duration = timedelta(seconds=seconds)
        if before_arrangement and current is not None:
            current.product_switch_budget_seconds = seconds
            staffing = copy.copy(current)
            staffing.pending_product_targets = {}
            staffing.product_switch_budget_seconds = 0
            duration += estimate_task_duration(
                staffing, op_data=getattr(self, "op_data", None)
            )
        has_dorm = (
            before_arrangement
            and current is not None
            and any(room.startswith("dormitory_") for room in current.plan)
        )
        finish = (
            self._scheduler_now() + duration + timedelta(seconds=60 if has_dorm else 15)
        )
        deadline = next(
            (
                pending
                for pending in self._arrangement_priority_tasks()
                if (finish >= pending.time if has_dorm else finish > pending.time)
            ),
            None,
        )
        if deadline is not None:
            raise ProductSwitchPriorityDeferred(
                f"整批切产物预计需要{duration.total_seconds():.0f}秒，"
                f"先执行{deadline.type.display_value}（{deadline.meta_data}）"
            )

    def _product_switch_log_context(self, tasks, before_arrangement):
        """仅保留有限条展示状态，跨让出调度沿用同一任务的设施切换。"""
        if not self._product_switching_enabled():
            return {}
        states = getattr(self, "_product_switch_log_states", {})
        self._product_switch_log_states = states
        context = {}
        for task in tasks:
            room, target = parse_product_task_meta(task.meta_data)
            owner = (
                (getattr(self, "task", None) or task) if before_arrangement else task
            )
            key = (id(owner), room)
            state = states.get(key)
            if state is not None and state["target"] != target:
                self._publish_product_switch_log(
                    state, "failed", "切换目标已变更，原切换未完成"
                )
                states.pop(key, None)
                state = None
            if state is None:
                state = {
                    "id": uuid4().hex,
                    "owner": owner,
                    "target": target,
                    "key": key,
                    "event": None,
                }
                states[key] = state
                while len(states) > 32:
                    oldest = next(iter(states))
                    self._publish_product_switch_log(states[oldest], "failed")
                    states.pop(oldest, None)
            state["waiting_logged"] = False
            context[room] = state
            while len(context) > 32:
                context.pop(next(iter(context)))
        return context

    def _product_switch_log_scope(self, room):
        state = getattr(self, "_active_product_switch_logs", {}).get(room)
        if state is None or state.get("terminal"):
            return nullcontext()
        return log_parent_context({"type": "production-switch", "id": state["id"]})

    def _start_product_switch_log(self, room, target, previous=None):
        state = getattr(self, "_active_product_switch_logs", {}).get(room)
        if state is None or state["target"] != target:
            return
        manufacture = target in MANUFACTURE_PRODUCTS
        definitions = MANUFACTURE_PRODUCTS if manufacture else TRADE_PRODUCTS
        product = definitions.get(target)
        before = definitions.get(previous)
        if product is None:
            return
        if state["event"] is not None:
            if (
                "previous" not in state["event"]
                and before is not None
                and previous != target
            ):
                state["event"]["previous"] = (
                    before.name if manufacture else before.strategy_name
                )
            if state.get("phase") == "waiting":
                self._publish_product_switch_log(state, "started")
            return
        if previous == target:
            return
        event = {
            "type": "production-switch",
            "id": state["id"],
            "room": room,
            "label": facility_label(room, getattr(self, "op_data", None)),
            "facility": "manufacture" if manufacture else "trade",
            "product": product.name if manufacture else product.strategy_name,
        }
        if before is not None:
            event["previous"] = before.name if manufacture else before.strategy_name
        state["event"] = event
        self._publish_product_switch_log(state, "started")

    def _publish_product_switch_log(self, state, phase, detail=None):
        event = state["event"]
        if event is None or state.get("terminal"):
            return
        snapshot = {**event, "phase": phase, "anchor": phase == "started"}
        parent = {"type": event["type"], "id": event["id"]}
        log_context = {"log_parent": parent, "log_room": event["room"]}
        operation = "产物" if event["facility"] == "manufacture" else "订单类型"
        if phase == "waiting":
            reason = str(detail).strip() or "切换尚未完成"
            snapshot["detail"] = reason[:2048]
            message = f"等待切换{event['label']} 的{operation}"
            logger.info(reason, extra=log_context)
            state["waiting_logged"] = True
        elif phase == "failed":
            message = f"{event['label']} 的{operation}切换未完成"
            if detail is not None:
                reason = str(detail).strip() or "操作已中断"
                snapshot["detail"] = reason[:2048]
                message += f"：{reason}"
        elif phase == "completed":
            message = f"已将{event['label']} 的{operation}切换为{event['product']}"
        elif "previous" in event:
            message = f"正在切换{event['label']} 的{operation} {event['previous']} → {event['product']}"
        else:
            message = f"正在将{event['label']} 的{operation}切换为{event['product']}"
        state["phase"] = phase
        logger.info(message, extra={**log_context, "log_event": snapshot})
        if phase in ("completed", "failed"):
            state["terminal"] = True
            states = getattr(self, "_product_switch_log_states", {})
            if states.get(state["key"]) is state:
                states.pop(state["key"])

    def _update_product_switch_log(self, room, phase, detail=None):
        state = getattr(self, "_active_product_switch_logs", {}).get(room)
        if state is not None:
            self._publish_product_switch_log(state, phase, detail)

    def switch_base_products(
        self,
        tasks: list[SchedulerTask],
        before_arrangement: bool = False,
    ):
        """批次失败时解除连续执行状态，成功后覆盖依赖本次切换的换班。"""
        previous = getattr(self, "_active_product_switch_logs", None)
        self._active_product_switch_logs = self._product_switch_log_context(
            tasks, before_arrangement
        )
        try:
            self._execute_product_switch_batch(tasks, before_arrangement)
        except BaseException as error:
            self._product_batch_active = False
            rooms = getattr(error, "rooms", ())
            for room, state in self._active_product_switch_logs.items():
                if rooms and room not in rooms:
                    continue
                if isinstance(
                    error, (ProductSwitchDeferred, ProductSwitchPriorityDeferred)
                ):
                    if not state["waiting_logged"]:
                        self._publish_product_switch_log(state, "waiting", str(error))
                else:
                    self._publish_product_switch_log(state, "failed", str(error))
            raise
        finally:
            if previous is None:
                self.__dict__.pop("_active_product_switch_logs", None)
            else:
                self._active_product_switch_logs = previous
        if not before_arrangement:
            self._product_batch_active = False

    def _execute_product_switch_batch(self, tasks, before_arrangement):
        """先巡检全部目标站，再按等待余数从小到大逐站完成切换。"""
        if not self._product_switching_enabled():
            self._discard_product_switches()
            return
        self._admit_product_switch_batch(tasks, before_arrangement)
        task_observations = []
        for task in tasks:
            room, target_product = parse_product_task_meta(task.meta_data)
            try:
                with self._product_switch_log_scope(room):
                    if target_product in MANUFACTURE_PRODUCTS:
                        observation = self._survey_manufacture_switch(
                            room, target_product
                        )
                        self._retain_manufacture_switch_progress(
                            task, observation, before_arrangement
                        )
                    else:
                        observation = self._survey_trade_switch(room, target_product)
            except RecognizeError as error:
                raise ProductSwitchFailed(str(error), [room]) from error
            task_observations.append((task, observation))

        locked_trade = [
            (task, observation)
            for task, observation in task_observations
            if observation["facility"] == "trade"
            and observation["needs_switch"]
            and not observation.get("switchable", True)
        ]
        if locked_trade:
            rooms = "、".join(
                self.translate_room(observation["room"])
                for _, observation in locked_trade
            )
            message = (
                f"{rooms}实际贸易站未达到3级，无法切换订单类型；"
                "请检查排班表设施等级与订单类型"
            )
            logger.error(message)
            raise ProductSwitchFailed(
                message, [observation["room"] for _, observation in locked_trade]
            )

        pending_manufacture = [
            observation
            for _, observation in task_observations
            if observation["facility"] == "manufacture" and observation["needs_switch"]
        ]
        accelerated_manufacture = [
            item for item in pending_manufacture if not item.get("natural_only", False)
        ]
        planned_drones = sum(item["drone_count"] for item in accelerated_manufacture)
        available = min(
            (item["available_drones"] for item in accelerated_manufacture),
            default=planned_drones,
        )
        logger.info(
            f"制造站批量切产物计划共需至多{planned_drones}架无人机，"
            f"当前可用{available}架"
        )
        deferred = []
        deferred_rooms = set()
        insufficient_drones = planned_drones > available
        allow_direct = getattr(
            getattr(config.conf, "product_switching", None),
            "direct_when_drones_insufficient",
            False,
        )
        if insufficient_drones and not allow_direct:
            for item in accelerated_manufacture:
                try:
                    with self._product_switch_log_scope(item["room"]):
                        refreshed = dict(
                            self._survey_manufacture_switch(
                                item["room"], item["target_product"]
                            )
                        )
                except RecognizeError as error:
                    raise ProductSwitchFailed(str(error), [item["room"]]) from error
                source_task = next(
                    task
                    for task, observation in task_observations
                    if observation is item
                )
                self._retain_manufacture_switch_progress(
                    source_task, refreshed, before_arrangement
                )
                item.clear()
                item.update(refreshed)
            pending_manufacture = [
                item for item in pending_manufacture if item["needs_switch"]
            ]
            accelerated_manufacture = [
                item
                for item in pending_manufacture
                if not item.get("natural_only", False)
            ]
            planned_drones = sum(
                item["drone_count"] for item in accelerated_manufacture
            )
            available = min(
                (item["available_drones"] for item in accelerated_manufacture),
                default=planned_drones,
            )
            insufficient_drones = planned_drones > available
            if insufficient_drones:
                rooms = [item["room"] for item in accelerated_manufacture]
                deferred.append(
                    ProductSwitchDeferred(
                        f"批量切产物无人机不足：需要{planned_drones}架，当前{available}架",
                        ready_at=self._estimate_product_switch_ready_at(
                            accelerated_manufacture, available
                        ),
                        rooms=rooms,
                    )
                )
                deferred_rooms.update(rooms)

        direct_switch_rooms = (
            {item["room"] for item in accelerated_manufacture}
            if insufficient_drones and allow_direct
            else set()
        )
        self._admit_product_switch_batch(
            tasks,
            before_arrangement,
            [item for _, item in task_observations],
            direct_rooms=direct_switch_rooms,
        )
        self._product_batch_active = True
        # 独立订单不使用无人机，在制造站等待资源前完成。
        if not before_arrangement:
            for _, observation in task_observations:
                if observation["facility"] == "trade" and observation["needs_switch"]:
                    try:
                        with self._product_switch_log_scope(observation["room"]):
                            self._change_trade_product(observation)
                    except RecognizeError as error:
                        raise ProductSwitchFailed(
                            str(error), [observation["room"]]
                        ) from error
            resolved_trade = {
                id(task)
                for task, observation in task_observations
                if observation["facility"] == "trade"
            }
            self.tasks[:] = [
                task for task in self.tasks if id(task) not in resolved_trade
            ]

        # 配方已生效的重试仍需完成数量确认，再移除切换任务。
        for task, observation in task_observations:
            if (
                observation["facility"] == "manufacture"
                and not observation["needs_switch"]
            ):
                try:
                    with self._product_switch_log_scope(observation["room"]):
                        self._change_manufacture_product(observation)
                except RecognizeError as error:
                    raise ProductSwitchFailed(
                        str(error), [observation["room"]]
                    ) from error
                self.tasks[:] = [other for other in self.tasks if other is not task]

        execution_order = sorted(
            pending_manufacture,
            key=lambda item: (
                item.get("current_remaining", 0)
                if item.get("natural_only")
                else item.get("wait_seconds", 0)
            ),
        )
        for observation in execution_order:
            item = observation
            room = item["room"]
            if room in deferred_rooms:
                continue
            try:
                if not item.get("natural_only") and room not in direct_switch_rooms:
                    with self._product_switch_log_scope(room):
                        self._execute_manufacture_acceleration(item)
            except ProductSwitchDeferred as error:
                if not allow_direct or item["available_drones"] >= item["drone_count"]:
                    error.rooms = error.rooms or (item["room"],)
                    deferred.append(error)
                    deferred_rooms.add(item["room"])
                    continue
                logger.warning(
                    "%s无人机在执行前变得不足，直接切换产物",
                    self.translate_room(item["room"]),
                )
                direct_switch_rooms.add(item["room"])
            except RecognizeError as error:
                raise ProductSwitchFailed(str(error), [item["room"]]) from error

            try:
                if observation.get("natural_only") and observation.get(
                    "current_remaining", 0
                ):
                    rate = observation.get("production_rate")
                    observed_at = observation.get("observed_at")
                    if (
                        not observation.get("production_rate_observed", True)
                        or rate is None
                        or not 0.1 <= rate <= 10
                        or not isinstance(observed_at, datetime)
                    ):
                        raise ProductSwitchDeferred(
                            f"{self.translate_room(room)}缺少有效生产倒计时，等待新的制造站观测",
                            rooms=[room],
                        )
                with self._product_switch_log_scope(room):
                    if room in direct_switch_rooms:
                        self._change_manufacture_product(observation, direct=True)
                    else:
                        self._change_manufacture_product(observation)
            except ProductSwitchDeferred as error:
                error.rooms = error.rooms or (room,)
                deferred.append(error)
                continue
            except RecognizeError as error:
                raise ProductSwitchFailed(str(error), [room]) from error
            source = next(
                task for task, item in task_observations if item is observation
            )
            owner = (
                (getattr(self, "task", None) or source)
                if before_arrangement
                else source
            )
            getattr(owner, "product_switch_progress", {}).pop(room, None)
            self.tasks[:] = [task for task in self.tasks if task is not source]

        if deferred:
            timed = [error for error in deferred if error.ready_at is not None]
            next_wait = (
                min(timed, key=lambda error: error.ready_at) if timed else deferred[0]
            )
            raise ProductSwitchDeferred(
                str(next_wait),
                ready_at=next_wait.ready_at,
                rooms=tuple(
                    dict.fromkeys(room for error in deferred for room in error.rooms)
                ),
                room_deferrals=deferred,
                log_reason=getattr(next_wait, "log_reason", None),
            )
        if before_arrangement:
            for _, observation in task_observations:
                if observation["facility"] == "trade" and observation["needs_switch"]:
                    try:
                        with self._product_switch_log_scope(observation["room"]):
                            self._change_trade_product(observation)
                    except RecognizeError as error:
                        raise ProductSwitchFailed(
                            str(error), [observation["room"]]
                        ) from error

        task_ids = {id(task) for task, _ in task_observations}
        self.tasks[:] = [task for task in self.tasks if id(task) not in task_ids]
        self.tasks.sort(
            key=lambda task: (bool(getattr(task, "execution_failure", None)), task.time)
        )
        logger.info("基建批量切换完成，共处理%d个生产站", len(task_observations))
