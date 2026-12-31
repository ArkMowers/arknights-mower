from contextlib import ExitStack
from typing import Literal
from uuid import uuid4

import cv2

from arknights_mower.utils import rapidocr
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.image import cropimg
from arknights_mower.utils.log import log_parent_context, logger
from arknights_mower.utils.manufacture_product import (
    MANUFACTURE_PRODUCTS,
    TRADE_PRODUCTS,
)
from arknights_mower.utils.operators import FACILITY_TYPE_IDS
from arknights_mower.utils.product_recognition import manufacture_detail_pause_state
from arknights_mower.utils.recognize import RecognizeError, Scene
from arknights_mower.utils.scheduler_task import TaskScope, TaskTypes
from arknights_mower.utils.selection_order import read_room_occupancy
from arknights_mower.utils.task_presentation import facility_label


class FacilityObservationMixin:
    """识别设施类型、制造产物和贸易策略，记录本轮观测。"""

    def _start_facility_observation(self, room, observation, scope, state_summary):
        observation.update(
            id=uuid4().hex,
            label=facility_label(room, self.op_data),
            state_summary=state_summary,
            moods={},
        )
        if scope is not None:
            scope.enter_context(
                log_parent_context(
                    {"type": "facility-observation", "id": observation["id"]}
                )
            )
        self._log_facility_observation(room, observation, "started", "正在读取干员心情")

    def _log_facility_observation(self, room, observation, phase, detail, agents=()):
        label = observation["label"]
        summary = observation["state_summary"]
        message = f"{label}：{summary}，{detail}" if summary else f"{label}：{detail}"
        agents = list(agents)
        logger.info(
            message,
            extra={
                "log_room": room,
                "log_agents": agents,
                "log_parent": {"type": "facility-observation", "id": observation["id"]},
                "log_event": {
                    "type": "facility-observation",
                    "id": observation["id"],
                    "phase": phase,
                    "anchor": phase == "started",
                    "room": room,
                    "label": label,
                    "agents": agents,
                    "summary": message,
                },
            },
        )

    def _log_room_mood(self, room, mood_data, *, observation=None):
        """保留读房返回的驻员顺序和心情，区分确认空位与未识别位置。"""
        details, agents = [], []
        for index, item in enumerate(mood_data, 1):
            if item.get("observed", True) is False:
                details.append(f"第{index}位干员未识别")
            elif name := item.get("agent"):
                agents.append(name)
                mood = (
                    item["mood"]
                    if observation is None
                    else observation["moods"].get(index)
                )
                mood_text = (
                    f"心情{round(mood, 3)}" if mood is not None else "心情未实读"
                )
                details.append(f"[[operator:{name}]]（{mood_text}）")
            else:
                details.append(f"第{index}位空位")
        summary = "、".join(details) if details else "未读取到干员心情"
        if observation is not None:
            self._log_facility_observation(
                room, observation, "completed", summary, agents
            )
            return
        logger.info(
            f"{facility_label(room, self.op_data)}：{summary}",
            extra={"log_room": room, "log_agents": agents},
        )

    def _product_ocr_text(self, scope) -> str:
        if rapidocr.engine is None:
            rapidocr.initialize_ocr()
        roi = cropimg(self.recog.img, scope)
        result = rapidocr.engine(
            roi,
            use_det=True,
            use_cls=False,
            use_rec=True,
        )[0]
        texts = []

        def collect(value):
            if isinstance(value, str):
                texts.append(value)
            elif isinstance(value, (list, tuple)):
                for item in value:
                    collect(item)

        collect(result)
        return "".join(texts).replace(" ", "")

    def read_manufacture_product(self) -> str:
        from arknights_mower.utils.product_recognition import manufacture_detail_product

        product_id = manufacture_detail_product(getattr(self.recog, "img", None))
        if product_id:
            logger.debug(f"识别到当前制造产物：{MANUFACTURE_PRODUCTS[product_id].name}")
            return product_id
        product_scope = (
            (self.recog.w * 1540 // 1920, self.recog.h * 330 // 1080),
            (self.recog.w * 1835 // 1920, self.recog.h * 430 // 1080),
        )
        text = self._product_ocr_text(product_scope)
        for product_id in ("gold", "exp3"):
            product = MANUFACTURE_PRODUCTS[product_id]
            if product.name in text:
                logger.debug(f"识别到当前制造产物：{product.name}")
                return product_id

        # 源石碎片标题位于复杂背景上，实机 OCR 可能为空；材料名位于纯色背景，
        # 同时还能直接区分固源岩和装置配方。
        material_scope = (
            (self.recog.w * 430 // 1920, self.recog.h * 330 // 1080),
            (self.recog.w * 650 // 1920, self.recog.h * 430 // 1080),
        )
        material_text = self._product_ocr_text(material_scope)
        material_products = {
            "固源岩": "orirock",
            "装置": "orirock_device",
        }
        for material, product_id in material_products.items():
            if material in material_text:
                logger.debug(
                    f"识别到当前制造产物：{MANUFACTURE_PRODUCTS[product_id].name}"
                )
                return product_id
        if "源石碎片" in text:
            raise RecognizeError(
                f"无法识别源石碎片配方：{material_text or 'OCR 无结果'}"
            )
        raise RecognizeError(f"无法识别当前制造产物：{text or 'OCR 无结果'}")

    def _work_room_panel(self, room):
        recog = getattr(self, "recog", None)
        frame = getattr(recog, "_img", None)
        if frame is None:
            frame = getattr(recog, "img", None)
        if getattr(frame, "shape", None) != (1080, 1920, 3):
            return None
        interval, attempts = self.selection_transition_timing()
        for attempt in range(attempts):
            if self.find("arrange_check_in_on"):
                state = "open"
            elif self.find("arrange_check_in"):
                state = "closed"
            else:
                state = None
            actual = self.detect_room()
            if actual == room and state:
                return state
            if actual != room:
                if attempt:
                    break
                self.recog.update()
            elif attempt + 1 < attempts:
                # 入房动画可能先显示房号，再显示可点击的进驻按钮。
                self.sleep(interval)
        raise RecognizeError(f"未确认{self.translate_room(room)}的房号与进驻按钮")

    def _visible_manufacture_product(self):
        from arknights_mower.utils.product_recognition import room_product_label

        label = self.recog.gray[925:975, 225:478]
        if not label.size:
            return None
        try:
            product = room_product_label(label)
            if product:
                return product
            if rapidocr.engine is None:
                rapidocr.initialize_ocr()
            normalized = cv2.normalize(label, None, 0, 255, cv2.NORM_MINMAX)
            lines = rapidocr.engine(
                normalized, use_det=False, use_cls=False, use_rec=True
            )[0]
            if lines and len(lines) == 1:
                text, confidence = lines[0]
                if confidence >= 0.98:
                    for product in ("gold", "exp3"):
                        if text == MANUFACTURE_PRODUCTS[product].name:
                            return product
        except MowerExit:
            raise
        except Exception as error:
            logger.debug(f"房间产物名称读取失败，进入制造详情：{error}")
        return None

    def _manufacture_is_idle(self) -> bool:
        """识别制造站因缺少材料且未补货而没有正在制造的状态。"""
        status_scope = (
            (self.recog.w * 1540 // 1920, self.recog.h * 430 // 1080),
            (self.recog.w * 1835 // 1920, self.recog.h * 700 // 1080),
        )
        text = self._product_ocr_text(status_scope)
        return "已完成" in text or "空闲中" in text or "00:00:00" in text

    def _cache_facility_state(self, room: str, facility: str, product: str) -> None:
        op_data = getattr(self, "op_data", None)
        if op_data is not None:
            op_data.update_facility_state(room, facility, product)

    def refresh_facility_state(
        self,
        room: str,
        *,
        facility_observation=None,
        facility_observation_scope: ExitStack | None = None,
        defer_trade_order=False,
        after_roster=None,
    ) -> bool:
        """进入房间读取心情时，按标题栏刷新实际设施类型、产物或订单。"""
        if not self._product_switching_enabled() and not getattr(
            self.op_data, "mood_calculation_enabled", False
        ):
            return False
        if not room.startswith("room_"):
            return False
        panel = self._work_room_panel(room)
        facility_by_name = {
            "制造站": "manufacture",
            "贸易站": "trade",
            "发电站": "power",
        }
        try:
            facility = facility_by_name.get(self.detect_room_type())
        except MowerExit:
            raise
        except Exception as e:
            logger.warning(f"刷新{self.translate_room(room)}设施类型失败：{e}")
            return False
        if facility is None:
            return False
        self.op_data.update_facility_state(room, facility)
        if facility != "manufacture":
            getattr(self, "_routine_drone_pauses", {}).pop(room, None)
        if facility == "power":
            return True
        if (
            facility == "trade"
            and getattr(getattr(self, "task", None), "type", None)
            == TaskTypes.RUN_ORDER
        ):
            logger.debug("跑单换人后跳过贸易站订单类型刷新")
            return False

        read_with_countdown = (
            facility == "trade"
            and defer_trade_order
            and facility_observation is not None
        )
        if read_with_countdown:
            facility_observation["order_pending"] = True
        if after_roster is not None or read_with_countdown:
            if after_roster is not None:
                after_roster.update(
                    facility=facility,
                    panel="open" if panel else None,
                    captured_at=getattr(self.recog, "capture_started_at", None),
                    frame=getattr(self.recog, "_img", None),
                )
            if facility_observation is not None:
                self._start_facility_observation(
                    room,
                    facility_observation,
                    facility_observation_scope,
                    "产物待确认" if facility == "manufacture" else "",
                )
            return False
        if facility == "trade":
            return self._read_room_trade_strategy(
                room, panel, facility_observation, facility_observation_scope
            )
        room_product = self._visible_manufacture_product() if panel else None
        return self._read_room_facility_product(
            room,
            facility,
            room_product,
            facility_observation,
            facility_observation_scope,
        )

    def _reuse_startup_trade_product(self, room):
        """初始化只复用同站未执行跑单的实测订单类型，保留切单前的实读。"""
        session = getattr(self, "_overview", None)
        if not session or not self._initial_mood_read_pending():
            return None
        state = self.op_data.facility_states.get(room, {})
        product = state.get("product")
        if state.get("facility") != "trade" or product not in TRADE_PRODUCTS:
            return None
        if self._product_switching_enabled():
            target = self.op_data.products.get(room)
            if target in TRADE_PRODUCTS and target != product:
                return None
            if any(
                room in (getattr(task, "pending_product_targets", None) or {})
                or task.type == TaskTypes.SWITCH_PRODUCT
                and task.meta_data.partition(",")[0] == room
                for task in self.tasks
            ):
                return None
        order = self.find_next_task(
            task_type=TaskTypes.RUN_ORDER, meta_data=room, scope=TaskScope.REPLAN
        )
        if (
            order is None
            or order.meta_data != room
            or getattr(order, "run_order_restore_pending", False)
            or getattr(order, "run_order_original_roster", None)
            or getattr(order, "emergency_original_roster", None)
            or getattr(order, "maintenance_replacement_run", False)
            or not session.defer_trade_check(room, product)
        ):
            return None
        return product

    def _read_room_trade_strategy(self, room, panel, observation, observation_scope):
        if observation and (cached := self._reuse_startup_trade_product(room)):
            observation["state_summary"] = (
                f"沿用上次识别的订单类型{TRADE_PRODUCTS[cached].strategy_name}"
            )
            return True
        trade_level = None
        if panel:
            planned_level = getattr(self.op_data, "facility_levels", {}).get(room)
            actual_product = (
                getattr(self.op_data, "facility_states", {})
                .get(room, {})
                .get("product")
            )
            target_product = getattr(self.op_data, "products", {}).get(room)
            needs_observed_order = (
                self._product_switching_enabled() and target_product in TRADE_PRODUCTS
            ) or actual_product == "orundum"
            if planned_level in (1, 2) and not needs_observed_order:
                summary = "按排班表，订单类型为龙门商法"
                if observation:
                    observation["state_summary"] = summary
                elif observation is not None:
                    self._start_facility_observation(
                        room, observation, observation_scope, summary
                    )
                return True
            trade_level = (
                3
                if planned_level == 3 and not needs_observed_order
                else self._observed_trade_level(room, panel=panel)
            )
        return self._read_room_facility_product(
            room,
            "trade",
            "lmd" if trade_level in (1, 2) else None,
            observation,
            observation_scope,
            trade_level=trade_level,
        )

    def _check_room_roster_frame(self, room, observation, *, sampled=False):
        frame = getattr(self.recog, "_img", None)
        captured_at = getattr(self.recog, "capture_started_at", None)
        if observation["frame"] is frame and observation["captured_at"] == captured_at:
            return
        if self._work_room_panel(room) != "open":
            raise RecognizeError(f"未确认{self.translate_room(room)}已展开的进驻面板")
        verified_frame = getattr(self.recog, "_img", None)
        verified_at = getattr(self.recog, "capture_started_at", None)
        if sampled and (verified_frame is not frame or verified_at != captured_at):
            raise RecognizeError(
                f"{self.translate_room(room)}的岗位读数与已确认画面不一致"
            )
        observation.update(frame=verified_frame, captured_at=verified_at)

    def _read_room_facility_product(
        self,
        room,
        facility,
        room_product,
        observation,
        observation_scope,
        *,
        trade_level=None,
    ):
        observed_product = None
        try:
            if facility == "trade" and not room_product:
                observed_product = self._observe_trade_strategy(
                    room,
                    retry_after=3,
                    **({"trade_level": trade_level} if trade_level is not None else {}),
                )
            else:
                if not room_product:
                    self._wait_drone_interface(
                        accelerate_template="manufacture_accelerate", retry_after=3
                    )
                    if self.detect_room() != room:
                        raise RecognizeError(
                            f"未确认{self.translate_room(room)}的制造详情页房号"
                        )
                observed_product = self._cache_facility_state_from_current_page(
                    room,
                    facility,
                    defer_log=True,
                    **({"room_product": room_product} if room_product else {}),
                )
            pauses = getattr(self, "_routine_drone_pauses", {})
            if (
                facility == "manufacture"
                and room in pauses
                and not room_product
                and observed_product
                and manufacture_detail_pause_state(self.recog.img) is False
            ):
                del pauses[room]
            if observed_product and observation is None:
                logger.info(observed_product[1], extra={"log_room": room})
        except MowerExit:
            raise
        except Exception as e:
            logger.warning(f"刷新{self.translate_room(room)}设施状态失败：{e}")
        if observation is not None:
            state_name = "产物" if facility == "manufacture" else "订单类型"
            summary = (
                f"{state_name}为{observed_product[0]}"
                if observed_product
                else f"{state_name}未确认"
            )
            if observation:
                observation["state_summary"] = summary
            else:
                self._start_facility_observation(
                    room, observation, observation_scope, summary
                )
        if room_product:
            return observed_product is not None
        if facility == "manufacture" and observed_product:
            # 产物和加速按钮已确认。制造页淡入时场景识别可能仍读到加工站标题。
            interval, attempts = self.selection_transition_timing()
            for _ in range(2):
                self.back(interval=interval)
                deadline = self._scheduler_monotonic() + interval * (attempts - 1)
                for sample in range(attempts):
                    if sample:
                        self.sleep(interval)
                    if (
                        not self.find("connecting")
                        and (
                            self.find("arrange_check_in")
                            or self.find("arrange_check_in_on")
                        )
                        and not self.find("manufacture_accelerate")
                        and self.detect_room() == room
                    ):
                        return True
                    if self._scheduler_monotonic() >= deadline:
                        break
                # 仅在原房间仍显示制造加速按钮时补发返回，未知画面交由房间恢复。
                if (
                    self.find("connecting")
                    or not self.find("manufacture_accelerate")
                    or self.detect_room() != room
                ):
                    break
            raise RecognizeError(f"未确认从制造产物页返回{self.translate_room(room)}")
        self.scene_graph_navigation(Scene.INFRA_DETAILS)
        return observed_product is not None

    def _observe_trade_strategy(self, room, *, trade_level=None, **navigation):
        self._wait_drone_interface(
            accelerate_template="bill_accelerate",
            page_template="order_label",
            **navigation,
        )
        return self._cache_facility_state_from_current_page(
            room,
            "trade",
            defer_log=True,
            **({"trade_level": trade_level} if trade_level is not None else {}),
        )

    def _observed_trade_level(self, room, *, panel=None):
        from arknights_mower.utils.product_recognition import trade_title_level

        recog = getattr(self, "recog", None)
        if panel == "open":
            occupancy = read_room_occupancy(getattr(recog, "gray", None))
            if occupancy is not None and occupancy[1] in (1, 2, 3):
                return occupancy[1]
        level = trade_title_level(getattr(recog, "img", None))
        if level is not None and (panel is not None or self.detect_room() == room):
            return level
        return None

    def _fixed_trade_product(self, room):
        if self._observed_trade_level(room) in (1, 2):
            return "lmd"
        return None

    def _read_trade_product_card(self) -> tuple[str, bool]:
        """从订单列表右下角卡片读取订单类型及是否允许切换。"""
        from arknights_mower.utils.product_recognition import (
            trade_card_obscured,
            trade_strategy_card,
        )

        # 订单标题出现时房间图标可能还没消失。只在两者同屏时补读一次。
        for attempt in range(2):
            frame = getattr(self.recog, "img", None)
            strategy = trade_strategy_card(frame)
            if strategy is not None or not trade_card_obscured(frame):
                break
            if attempt or self.find("order_label") is None:
                raise RecognizeError("贸易站订单类型仍被房间界面遮挡")
            self.sleep(0.2)
            if self.find("order_label") is None or self.scene() != Scene.ORDER_LIST:
                raise RecognizeError("补读订单类型时未确认贸易站订单列表")
        if strategy is not None:
            product_id, switchable = strategy
        else:
            scope = (
                (self.recog.w * 1400 // 1920, self.recog.h * 840 // 1080),
                (self.recog.w * 1810 // 1920, self.recog.h * 1040 // 1080),
            )
            text = self._product_ocr_text(scope)
            locked = "3级后可切换" in text or ("3级" in text and "切换" in text)
            if "开采协力" in text:
                product_id = "orundum"
            elif "龙门商法" in text or locked:
                product_id = "lmd"
            else:
                raise RecognizeError(
                    f"无法识别当前贸易站订单类型：{text or 'OCR 无结果'}"
                )
            switchable = not locked
        logger.debug(
            f"识别到当前贸易站订单类型：{TRADE_PRODUCTS[product_id].strategy_name}"
        )
        if not switchable:
            logger.debug("识别到低等级贸易站，订单类型固定为龙门商法")
        return product_id, switchable

    def _cache_facility_state_from_current_page(
        self,
        room: str,
        facility: Literal["manufacture", "trade"],
        *,
        defer_log: bool = False,
        room_product: str | None = None,
        trade_level: int | None = None,
    ) -> tuple[str, str] | None:
        """在当前生产页面顺带更新设施状态，不进入或退出任何页面。"""
        if not self._product_switching_enabled() and not getattr(
            self.op_data, "mood_calculation_enabled", False
        ):
            return
        if facility not in ("manufacture", "trade"):
            raise ValueError(f"未知设施类型：{facility}")
        try:
            if facility == "manufacture":
                product = room_product or self.read_manufacture_product()
                label = MANUFACTURE_PRODUCTS[product].name
            else:
                product = room_product
                if product is None:
                    if trade_level is None:
                        trade_level = self._observed_trade_level(room)
                    product = (
                        "lmd"
                        if trade_level in (1, 2)
                        else self._read_trade_product_card()[0]
                    )
                label = TRADE_PRODUCTS[product].strategy_name
            self._cache_facility_state(room, facility, product)
            description = "识别产物" if facility == "manufacture" else "识别订单类型"
            message = f"{facility_label(room, self.op_data)}：{description}为{label}，已更新设施状态记录"
            if defer_log:
                return label, message
            logger.info(message, extra={"log_room": room})
        except MowerExit:
            raise
        except Exception as e:
            logger.warning(f"刷新{self.translate_room(room)}设施状态失败：{e}")

    def _work_room_facility(self, room):
        state = getattr(self.op_data, "facility_states", {}).get(room, {})
        if (facility := state.get("facility")) is not None:
            return facility
        slots = self.op_data.plan.get(room, ())
        return (
            FACILITY_TYPE_IDS.get(getattr(slots[0], "facility", "")) if slots else None
        )

    def _confirmed_empty_manufacture_room(self, room):
        return (
            room in getattr(self, "_confirmed_empty_work_rooms", ())
            and self._work_room_facility(room) == "manufacture"
        )
