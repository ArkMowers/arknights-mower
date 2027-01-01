from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum, auto
from uuid import uuid4

from arknights_mower.data import workshop_formula
from arknights_mower.solvers.record import (
    apply_workshop_inventory,
    get_inventory_counts,
    invalidate_workshop_inventory,
    save_current_state,
    save_exception,
)
from arknights_mower.utils import config
from arknights_mower.utils.config.conf import WorkShopItem
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.adb_client.server import SharedADBError
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.email import send_message
from arknights_mower.utils.log import logger
from arknights_mower.utils.operators import Operator
from arknights_mower.utils.recognize import Scene
from arknights_mower.utils.workshop_ui import (
    CONFIRM_OPERATOR,
    FORMULA_TABS,
    OPEN_FORMULA,
    scale_point,
)

# 工作台重读时如果已经切换页面，继续识别新场景，不将其视为因果读数失败。
_DEER_PAGE_CHANGED = object()


class _BatchResult(Enum):
    """FINISH 结束当前干员的加工，STOP 同时停止连续换人，ABORT 直接返回。"""

    CONFIRMED = auto()
    RESELECT = auto()
    RECHECK_SCENE = auto()
    FINISH = auto()
    STOP = auto()
    ABORT = auto()


@dataclass(slots=True)
class _WorkshopPlan:
    """单次加工使用的配置、可用库存和剩余心情，不跨干员共享。"""

    agent: str
    operator: Operator
    manual_selection: bool
    mood_budget: float
    inventory: dict[str, int]
    group: dict[str, dict[str, WorkShopItem]]
    recipe_moods: dict[str, float]
    blocked_materials: set[str]
    gap: int | None = None

    @property
    def is_deer(self) -> bool:
        return self.agent == "九色鹿"

    def available_queue(self):
        """按当前库存和剩余心情重选配方，九色鹿每次只选当前阶段的首个候选。"""
        from arknights_mower.utils.workshop_limits import (
            batch_limit,
            blocked_workshop_recipes,
            deer_recipe_ready,
        )
        from arknights_mower.utils.workshop_recipes import manual_elite_recipe_order

        rejected = blocked_workshop_recipes(self.inventory)
        queue = deque()
        for tab, entries in self.group.items():
            eligible = {
                name: setting
                for name, setting in entries.items()
                if name not in self.blocked_materials
                and name not in rejected
                and (
                    not self.is_deer
                    or self.gap is None
                    or deer_recipe_ready(workshop_formula[name], self.gap)
                )
                and self.recipe_moods[name] <= self.mood_budget
                and batch_limit(
                    name,
                    workshop_formula[name],
                    setting,
                    self.inventory,
                    operator=self.agent,
                )
                > 0
            }
            if not eligible:
                continue
            if self.is_deer:
                queue.append((tab, (next(iter(eligible)),)))
                break
            if self.manual_selection and tab == "精英材料":
                eligible = tuple(
                    manual_elite_recipe_order(
                        eligible, workshop_formula, self.inventory
                    )
                )
            queue.append((tab, eligible))
        return queue

    def reject_visible_recipe(self, name):
        from arknights_mower.utils.workshop_limits import reject_workshop_recipe

        reject_workshop_recipe(name, self.inventory)
        self.blocked_materials.add(name)
        logger.info(f"检测到{name}不满足条件，跳过", extra=_selection_log(name))


def _selection_log(name):
    from arknights_mower.utils.workshop_limits import recipe_quantities

    quantities = recipe_quantities(name, workshop_formula[name])
    return {
        "log_room": "factory",
        "log_event": {
            "type": "workshop-material",
            "name": name,
            "item": quantities[0] if quantities else name,
        },
    }


def _group_recipes(agent, item_list, assume_maximum):
    from arknights_mower.utils.workshop_mood import mood_cost, operator_mood_rules

    is_deer = agent == "九色鹿"
    mood_rules, mood_rules_known = operator_mood_rules(
        agent, assume_maximum=assume_maximum
    )
    inventory_data = get_inventory_counts()
    seen = set()
    group = defaultdict(dict)
    recipe_moods = {}
    for item in item_list:
        for name in item.item_names:
            if name in seen:
                logger.warning(
                    f"当前干员{agent}的加工站配置中存在重复材料{item.item_names}，以第一个设置为准"
                )
                continue
            seen.add(name)
            metadata = workshop_formula[name]
            if is_deer and metadata["apCost"] > 4:
                logger.warning("跳过心情大于4消耗的材料")
            else:
                group[metadata["tab"]][name] = item
                recipe_moods[name] = mood_cost(
                    name, metadata, mood_rules, mood_rules_known
                )
    return inventory_data, group, recipe_moods


@dataclass(frozen=True, slots=True)
class _WorkshopBatch:
    """从点击加工到结果确认，使用同一配方、次数和原料清单。"""

    agent: str
    name: str
    material: dict
    count: int
    mood_per_craft: float
    output: str
    costs: dict[str, int]


class WorkshopExecutionMixin:
    """选择配方，提交加工并根据确认结果更新库存和心情。"""

    def _find_workshop_recipe(self, tab, candidates, *, ranked, reject, can_scan):
        """扫描当前页签；有优先级时记住候补所在页，返回前重新确认。"""
        active = dict.fromkeys(candidates)
        observed = {}
        previous = None
        page = 0

        def scroll():
            self.swipe_noinertia(
                (0.5 * self.recog.w, 0.9 * self.recog.h), (0, -700), interval=1
            )

        def visible_recipes(rows):
            visible = {}
            for name, box, valid in rows:
                if name not in active:
                    continue
                if valid:
                    visible[name] = box
                    if not ranked:
                        break
                else:
                    reject(name)
                    del active[name]
                    observed.pop(name, None)
                    visible.pop(name, None)
            return visible

        while active and can_scan():
            rows = self.item_list()
            visible = visible_recipes(rows)
            if visible and not ranked:
                return next(iter(visible.items()))
            for name in visible:
                observed.setdefault(name, page)

            preferred = next(iter(active), None)
            if preferred in visible:
                return preferred, visible[preferred]
            names = tuple(name for name, _, _ in rows)
            logger.debug(f"[workshop-scan] tab={tab} page={page} current_scan={names}")
            if not active or preferred in observed or names == previous:
                break
            previous = names
            scroll()
            page += 1

        target = next((name for name in active if name in observed), None)
        if target is None or not can_scan():
            return None
        if target in visible:
            return target, visible[target]

        # 只保存页码。返回候补所在页后，以当前画面确认名称、可用状态和点击位置。
        self.tap(scale_point(self.recog, FORMULA_TABS["芯片"]), interval=0.2)
        self.tap(scale_point(self.recog, FORMULA_TABS[tab]), interval=0.2)
        for _ in range(observed[target]):
            if not can_scan():
                return None
            scroll()
        if can_scan():
            visible = visible_recipes(self.item_list())
            for name in active:
                if name in visible:
                    return name, visible[name]
        return None

    def generate_product(self, agent: str, *, task=None, snapshot=None):
        """在当前干员的加工配置有效时执行，执行失败返回 False，停止请求向外传递。"""
        from arknights_mower.utils.workshop_automation import workshop_task_snapshot

        try:
            if snapshot is None:
                snapshot = workshop_task_snapshot(task)
            if snapshot is None or not snapshot.is_current():
                return
            plan = self._prepare_workshop_plan(agent, snapshot)
            if plan is not None:
                return self._run_workshop(plan, snapshot)
        except MowerExit:
            raise
        except (DeviceRecoveryError, SharedADBError):
            raise
        except Exception as e:
            save_exception(e)
            logger.exception(e)
            return False

    def _prepare_workshop_plan(self, agent, snapshot):
        from arknights_mower.utils.workshop_automation import restore_if_no_plans
        from arknights_mower.utils.workshop_limits import workshop_candidate_mood
        from arknights_mower.utils.workshop_recommendation import scope_workshop_items

        settings = snapshot.settings
        operator_setting = next((s for s in settings if s.operator == agent), None)
        if operator_setting is None:
            logger.info(f"当前干员{agent}不在加工站配置中")
            return
        manual_selection = operator_setting.source == "manual" and agent != "九色鹿"
        item_list = scope_workshop_items(
            agent, operator_setting.items, workshop_formula
        )
        if not item_list:
            logger.info(f"{agent}没有符合材料范围的加工配置，跳过")
            return
        operator = self.op_data.operators[agent]
        mood = workshop_candidate_mood(self.op_data, agent)
        mood_budget = max(0, min(24, mood)) if mood is not None else 0
        if mood_budget < 1:
            logger.info(f"{agent}心情不足1点，跳过加工任务")
            return
        if getattr(self.op_data, "mood_calculation_enabled", False):
            # 卡片下界只收紧预测，不写入房间实读或刷新观测时间。
            self.op_data.mood_model.moods[agent] = mood_budget
            self.op_data.mood_model.revision += 1
        restore_if_no_plans()
        if not snapshot.is_current():
            return
        inventory, group, recipe_moods = _group_recipes(
            agent, item_list, getattr(self.op_data, "mood_calculation_enabled", False)
        )
        return _WorkshopPlan(
            agent=agent,
            operator=operator,
            manual_selection=manual_selection,
            mood_budget=mood_budget,
            inventory=inventory,
            group=group,
            recipe_moods=recipe_moods,
            blocked_materials=set(),
        )

    def _read_deer_gap(self):
        for attempt in range(3):
            if attempt:
                self.sleep()
                self.recog.update()
                if self.factory_scene() != Scene.FACTORY_DASHBOARD:
                    return _DEER_PAGE_CHANGED
            causality = self.digit_reader.get_deer_causality(self.recog.gray)
            if causality is not None:
                return 40 - causality
        logger.error("九色鹿因果数字模板匹配失败，停止加工")
        return None

    def _run_workshop(self, plan, snapshot):
        """在同一个五分钟期限内处理工作台、配方页和收取页。"""
        agent = plan.agent
        unknown_cnt = 0
        tab_queue = plan.available_queue()
        reset_scan = True
        if not tab_queue:
            logger.info(
                f"{agent}当前心情{plan.mood_budget:.2f}，没有可加工材料，跳过加工"
            )
            return
        tab_pos = {
            name: scale_point(self.recog, point) for name, point in FORMULA_TABS.items()
        }
        current_material = None
        current_name = None
        phase = "enter"
        stop_handoff = False
        deadline = self._scheduler_now() + timedelta(minutes=5)

        def can_scan():
            return snapshot.is_current() and self._scheduler_now() <= deadline

        while True:
            if not snapshot.is_current():
                break
            if self._scheduler_now() > deadline:
                raise Exception("循环运行时间超过 5 分钟，可能卡死")
            scene = self.factory_scene()
            if phase == "open_formula" and scene in (
                Scene.FACTORY_ROOM,
                Scene.INFRA_MAIN,
            ):
                phase = "select"
            if scene == Scene.UNKNOWN:
                unknown_cnt += 1
                if unknown_cnt > 5:
                    unknown_cnt = 0
                    self.back_to_infrastructure()
                    self.enter_room("factory")
                    if phase == "open_formula":
                        phase = "select"
                else:
                    self.sleep()
            elif scene == Scene.CONNECTING:
                self.sleep()
            elif self.find("arrange_check_in") or self.find("arrange_check_in_small"):
                self.tap(scale_point(self.recog, CONFIRM_OPERATOR), interval=0.5)
            elif scene == Scene.FACTORY_DASHBOARD:
                # 等待配方页时，迟到的工作台帧不重复触发点击或因果读取。
                if phase in ("enter", "select") and plan.is_deer:
                    observed_gap = self._read_deer_gap()
                    if observed_gap is _DEER_PAGE_CHANGED:
                        continue
                    plan.gap = observed_gap
                    if plan.gap is None:
                        return
                if phase == "enter":
                    if plan.is_deer:
                        logger.debug(f"初次记录九色鹿技能差值{plan.gap}")
                    phase = "select"
                elif phase == "select":
                    if plan.is_deer:
                        tab_queue = plan.available_queue()
                        if not tab_queue:
                            logger.info("九色鹿当前因果阶段没有可加工材料，结束加工")
                            break
                    self.tap(scale_point(self.recog, OPEN_FORMULA), interval=0.5)
                    phase = "open_formula"
                elif phase == "process":
                    result = self._process_workshop_batch(
                        plan, snapshot, current_name, current_material
                    )
                    if result is _BatchResult.RECHECK_SCENE:
                        continue
                    if result is _BatchResult.ABORT:
                        return
                    if result in (_BatchResult.FINISH, _BatchResult.STOP):
                        stop_handoff = result is _BatchResult.STOP
                        break
                    tab_queue = plan.available_queue()
                    reset_scan = True
                    phase = "select"
                    if result is _BatchResult.RESELECT:
                        continue
                    if not tab_queue:
                        logger.info(
                            f"{agent}当前心情{plan.mood_budget:.2f}，已无可加工材料，结束加工"
                        )
                        break
            elif scene == Scene.FACTORY_FORMULA:
                if phase == "open_formula":
                    phase = "select"
                if phase in ["enter", "process"]:
                    self.back()
                else:
                    if reset_scan:
                        # 重新切换材料则重头开始
                        self.tap(tab_pos["芯片"], interval=0.2)
                        self.tap(tab_pos["基建材料"], interval=0.2)
                        logger.debug("切换到基建材料页")
                        reset_scan = False
                    if not tab_queue:
                        logger.info("没有任何材料满足条件，任务结束")
                        break
                    tab, candidates = tab_queue.popleft()
                    self.tap(tab_pos[tab], interval=0.2)
                    logger.info(f"开始检索{tab}的材料")
                    selected = self._find_workshop_recipe(
                        tab,
                        candidates,
                        ranked=plan.manual_selection and tab == "精英材料",
                        reject=plan.reject_visible_recipe,
                        can_scan=can_scan,
                    )
                    if selected is not None:
                        current_name, pos = selected
                        current_material = workshop_formula[current_name]
                        logger.info(
                            f"检测到{current_name}满足条件，开始加工",
                            extra=_selection_log(current_name),
                        )
                        self.tap(
                            (
                                (pos[0][0] + pos[1][0]) / 2,
                                (pos[0][1] + pos[1][1]) / 2,
                            ),
                            interval=0.5,
                        )
                        phase = "process"
                    elif plan.is_deer and any(
                        name in plan.blocked_materials for name in candidates
                    ):
                        tab_queue = plan.available_queue()
                        reset_scan = True

            elif scene == Scene.FACTORY_PRODUCT_COLLECT:
                self.recog.save_screencap("workshop")
                self.back()
            elif scene == Scene.FACTORY_ROOM:
                self.tap((self.recog.w * 0.1, self.recog.h * 0.95), 0.5)
            elif scene == Scene.INFRA_MAIN:
                self.enter_room("factory")
            self.recog.update()
        self.back()
        self.back_to_infrastructure()
        if stop_handoff:
            return False

    def _process_workshop_batch(self, plan, snapshot, current_name, current_material):
        from arknights_mower.utils.workshop_limits import (
            batch_limit,
            deer_batch_limit,
            recipe_quantities,
            reject_workshop_recipe,
        )

        agent = plan.agent
        add_btn = (self.recog.w * 0.84, self.recog.h * 0.4)
        plan.inventory = get_inventory_counts()
        batch_count = batch_limit(
            current_name,
            current_material,
            plan.group[current_material["tab"]][current_name],
            plan.inventory,
            operator=agent,
        )
        if batch_count == 0:
            return _BatchResult.RESELECT
        ap_cost = current_material["apCost"]
        material_tab = current_material["tab"]
        per_craft_mood = plan.recipe_moods[current_name]
        batch_count = min(batch_count, int(plan.mood_budget // per_craft_mood))
        if batch_count == 0:
            plan.blocked_materials.add(current_name)
            return _BatchResult.RESELECT
        is_crit = ap_cost == 4 and material_tab == "精英材料"
        if plan.is_deer:
            mood = (
                plan.mood_budget
                if getattr(self.op_data, "mood_calculation_enabled", False)
                else self.op_data.operators[agent].mood
            )
            observed_gap = self._read_deer_gap()
            if observed_gap is _DEER_PAGE_CHANGED:
                return _BatchResult.RECHECK_SCENE
            plan.gap = observed_gap
            if plan.gap is None:
                return _BatchResult.ABORT
            logger.debug(f"九色鹿技能差值{plan.gap}")
            if plan.gap > 40:
                logger.error("识别九色鹿阈值出错拉!任务停止")
                return _BatchResult.ABORT
            if 0 <= plan.gap < 5:
                if mood < 4:
                    logger.info("暴击心情不足，任务结束")
                    return _BatchResult.FINISH
                if not is_crit:
                    logger.info("检测到九色鹿即将暴击，即将切换成暴击用材料")
                    return _BatchResult.RESELECT
            if plan.gap >= 5 and is_crit:
                logger.info("切换成垫刀材料")
                return _BatchResult.RESELECT
            batch_count = (
                1 if is_crit else min(batch_count, deer_batch_limit(plan.gap, ap_cost))
            )
        produce_btn = (self.recog.w * 0.88, self.recog.h * 0.88)
        batch_count = int(batch_count)
        output, _, costs = recipe_quantities(current_name, current_material)
        product = {"name": current_name, "item": output}
        logger.info(
            f"[[operator:{agent}]]加工{current_name}：库存{plan.inventory[output]}，"
            f"上限{plan.group[material_tab][current_name].self_upper_limit}，"
            f"本批最多{batch_count}次",
            extra={
                "log_room": "factory",
                "log_agents": [agent],
                "log_event": {"type": "workshop-material", **product},
            },
        )
        # 选中配方时数量为一。逐次增加可避免 MAX 超出库存缺口。
        for _ in range(batch_count - 1):
            self.tap(add_btn, interval=0.1)
        warning = self.find("factory_warning")
        valid = self.item_valid()
        if warning or not valid:
            if not valid and not warning:
                # Retain the rejection across workers with the same stock.
                reject_workshop_recipe(current_name, plan.inventory)
                plan.blocked_materials.add(current_name)
                logger.info("检测到当前材料用完，切换其他材料")
                return _BatchResult.RESELECT
            logger.info("检测到干员心情见底或材料不足，任务结束")
            if not getattr(self.op_data, "mood_calculation_enabled", False):
                self.op_data.operators[agent].mood = 0
                self.op_data.operators[agent].time_stamp = self._scheduler_now()
                self.op_data.operators[agent].mood_is_prediction = True
            return _BatchResult.FINISH
        batch = _WorkshopBatch(
            agent,
            current_name,
            current_material,
            batch_count,
            per_craft_mood,
            output,
            costs,
        )
        delta, result = self._submit_workshop_batch(snapshot, batch, produce_btn)
        if delta is not None:
            self._finish_workshop_batch(plan, batch, delta, is_crit)
        return result

    def _warn_workshop_mood(self, agent, message):
        # 连续存档故障只提示一次，整批心情保存成功后再允许同一提示。
        if getattr(self, "_workshop_mood_warning", None) != message:
            self._workshop_mood_warning = message
            logger.warning(
                f"[[operator:{agent}]]{message}",
                extra={"log_room": "factory", "log_agents": [agent]},
            )

    @staticmethod
    def _save_workshop_mood():
        try:
            return save_current_state() is not False
        except MowerExit:
            raise
        except Exception:
            logger.debug("加工心情存档异常", exc_info=True)
            return False

    def _confirm_workshop_mood(self, batch, event_id, changes):
        model = self.op_data.mood_model
        try:
            model.event(event_id, changes)
        except MowerExit:
            raise
        except Exception:
            # 事件可能已经部分生效，不能重放心情扣减。
            model.invalidate_prediction(batch.agent)
            logger.debug("加工心情事件更新异常", exc_info=True)
            self._warn_workshop_mood(
                batch.agent, "加工已完成，心情更新失败，等待读取实际心情"
            )
            return False
        if not self._save_workshop_mood():
            self._warn_workshop_mood(
                batch.agent, "加工已完成，心情存档失败，重启后将重新读取心情"
            )
            return False
        self._workshop_mood_warning = None
        return True

    def _submit_workshop_batch(self, snapshot, batch, produce_btn):
        """锁内复核配置并提交，锁外确认产物。分别返回已确认的库存变化和后续动作。"""
        from arknights_mower.utils.workshop_config import workshop_lock
        from arknights_mower.utils.workshop_limits import batch_delta

        mood_event_id = str(uuid4())
        mood_delta = {batch.agent: -batch.count * batch.mood_per_craft}
        model = None
        submission_attempted = False
        product_seen = False
        try:
            # 只在提交时持有配置锁，松锁后再读取加工结果。
            with workshop_lock:
                if not snapshot.is_current():
                    return None, _BatchResult.FINISH
                if getattr(self.op_data, "mood_calculation_enabled", False):
                    model = self.op_data.mood_model
                    model.begin_event(mood_event_id, mood_delta)
                    if not self._save_workshop_mood():
                        self._warn_workshop_mood(
                            batch.agent, "加工前无法保存心情，本次未提交"
                        )
                        return None, _BatchResult.STOP
                submission_attempted = True
                self.tap(produce_btn, interval=2)
            for _ in range(11):
                if self.factory_scene() == Scene.FACTORY_PRODUCT_COLLECT:
                    break
                self.sleep()
            else:
                raise ValueError("未确认加工完成")
            product_seen = True
            self.recog.save_screencap("workshop")
            delta = batch_delta(
                batch.name, batch.material, batch.count, operator=batch.agent
            )
            apply_workshop_inventory(delta)
        except Exception:
            if submission_attempted:
                if model is not None:
                    model.invalidate_prediction(batch.agent)
                uncertain = [batch.output, *batch.costs]
                if batch.material.get("goldCost"):
                    uncertain.append("龙门币")
                invalidate_workshop_inventory(uncertain, keep_last_confirmed=True)
                reason = (
                    "已完成，但库存同步失败" if product_seen else "后未能确认加工完成"
                )
                send_message(
                    f"{batch.agent}加工{batch.name}{reason}，已暂停相关材料的加工，请重新读取仓库。",
                    subject="加工库存同步失败"
                    if product_seen
                    else "材料加工结果未确认",
                    level="WARNING",
                )
            raise
        finally:
            if model is not None and not submission_attempted:
                model.pending_events.pop(mood_event_id, None)

        # 库存已单独提交。心情更新失败不能撤销库存或重放加工。
        mood_saved = model is None or self._confirm_workshop_mood(
            batch, mood_event_id, mood_delta
        )
        return delta, _BatchResult.CONFIRMED if mood_saved else _BatchResult.STOP

    def _finish_workshop_batch(self, plan, batch, delta, is_crit):
        """确认库存后再派发专精，九色鹿的垫刀阶段沿用原配方计划。"""
        product = {"name": batch.name, "item": batch.output}
        finish_deer_cycle = plan.is_deer and not is_crit
        if config.conf.mastery_enabled and not finish_deer_cycle:
            from arknights_mower.utils.mastery_recommendation import (
                auto_schedule_mastery_tasks,
            )

            try:
                ready = auto_schedule_mastery_tasks(inventory=get_inventory_counts())
                self._dispatch_scan_start_tasks(ready["scheduled"])
            except (MowerExit, DeviceRecoveryError, SharedADBError):
                raise
            except Exception:
                logger.exception("加工库存已确认，但专精任务派发失败")
        if config.conf.workshop_auto_active and not finish_deer_cycle:
            from arknights_mower.utils.workshop_automation import (
                update_workshop_config,
            )

            update_workshop_config()
        logger.info(
            f"[[operator:{batch.agent}]]加工{batch.name}完成{batch.count}次，"
            "库存变化："
            + "、".join(f"{name}{change:+d}" for name, change in delta.items()),
            extra={
                "log_room": "factory",
                "log_agents": [batch.agent],
                "log_event": {
                    "type": "workshop-result",
                    "product": product,
                    "changes": [
                        {"name": name, "delta": change}
                        for name, change in delta.items()
                    ],
                },
            },
        )
        plan.inventory = get_inventory_counts()
        plan.blocked_materials.clear()
        plan.mood_budget = max(0, plan.mood_budget - batch.count * batch.mood_per_craft)
        if plan.is_deer:
            plan.gap = None
        if not getattr(self.op_data, "mood_calculation_enabled", False):
            plan.operator.mood = plan.mood_budget
            plan.operator.time_stamp = self._scheduler_now()
            plan.operator.mood_is_prediction = True
