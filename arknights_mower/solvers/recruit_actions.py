"""只处理用户指定的公招位。每次消耗前核对当前画面，提交后不重发。"""

import re
import sqlite3
from datetime import timedelta
from time import monotonic, time

import cv2

from arknights_mower.utils import (
    rapidocr,
    recruitment_manual,
)
from arknights_mower.utils import (
    recruitment_actions as actions,
)
from arknights_mower.utils.csleep import MowerExit
from arknights_mower.utils.device.io_budget import device_io_budget
from arknights_mower.utils.device.recovery import DeviceRecoveryError
from arknights_mower.utils.image import cropimg, loadres
from arknights_mower.utils.log import logger
from arknights_mower.utils.recognize import Scene
from arknights_mower.utils.recruitment_actions import Conflict
from arknights_mower.utils.vector import va


def _read(frame, region):
    if getattr(frame, "shape", None) != (1080, 1920, 3) or rapidocr.engine is None:
        return []
    deadline = monotonic() + 2
    with device_io_budget(lambda: deadline - monotonic()):
        lines, _ = rapidocr.engine(cropimg(frame, region), use_cls=False)
    return [
        (box, re.sub(r"\s+", "", text))
        for box, text, score in lines or ()
        if score >= 0.9
    ]


def rush_button(frame, origin):
    # 左侧红色按钮是停止招募，绝不能进入点击区域。
    start = va(origin, (305, 237))
    boxes = [
        box
        for box, text in _read(frame, (start, va(origin, (915, 366))))
        if text == "立即招募"
    ]
    if len(boxes) != 1:
        return None
    return va(start, tuple(int(sum(axis) / 4) for axis in zip(*boxes[0])))


def confirm_rush(solver):
    frame = solver.recog.img
    if getattr(frame, "shape", None) != (1080, 1920, 3):
        return None
    # 两个对话框使用同一个确认图案，加急的确认按钮更靠右。
    icon = loadres("recruit/refresh_comfirm")
    area = cropimg(frame, ((1360, 704), (1520, 815)))
    _, score, _, pos = cv2.minMaxLoc(
        cv2.matchTemplate(area, icon, cv2.TM_CCOEFF_NORMED)
    )
    if score < 0.85:
        return None
    if rapidocr.engine is None:
        return None
    deadline = monotonic() + 1
    with device_io_budget(lambda: deadline - monotonic()):
        message = rapidocr.engine(
            cropimg(frame, ((664, 607), (1240, 663))),
            use_det=False,
            use_cls=False,
            use_rec=True,
        )[0]
    if (
        not message
        or len(message) != 1
        or message[0][1] < 0.9
        or not re.fullmatch(
            r"是否消耗一张加急许可立即完成招募[?？]?", re.sub(r"\s+", "", message[0][0])
        )
    ):
        return None
    return va((1360 + icon.shape[1] // 2, 704 + icon.shape[0] // 2), pos)


def _locate(solver, name):
    origin = solver.segments[solver.recruit_index][0]
    return solver.find(name, scope=[va(origin, p) for p in solver.find_scope[name]])


def _collect(solver, item, button):
    slot = item["slot"]
    actions.check_running(item)
    solver._record("observe_slot", slot, "completed")
    solver._record("request_collection", slot)
    solver.tap(button)
    for _ in range(20):
        scene = solver.scene()
        if scene == Scene.RECRUIT_AGENT:
            if solver.recruit_result():
                raise Conflict("未识别到招募结果，请核对游戏画面")
        elif scene == Scene.SKIP:
            solver.tap_element("skip")
        elif scene == Scene.RECRUIT_MAIN and (
            empty := _locate(solver, "recruit/begin_recruit")
        ):
            solver._record("observe_slot", slot, "available")
            _read_after_collection(solver, item, empty)
            return
        elif scene in solver.waiting_scene:
            solver.waiting_solver()
        else:
            solver.sleep(0.5)
    raise Conflict("尚未确认收取结果，请核对游戏画面")


def _read_after_collection(solver, item, empty):
    """收取已完成，只读取本位的新标签，不进入自动招募或刷新流程。"""
    slot = item["slot"]
    actions.check_running(item)
    solver.ticket_number = solver.get_ticket_number()
    if not solver.ticket_number:
        return
    solver.tap(empty)
    if not solver.wait_for_scene_stable(Scene.RECRUIT_TAGS):
        solver._record("recognition_failed", slot, "tags", "tag_page_not_visible")
        logger.warning("%s号招募位：已收取，未进入标签选择", slot)
        return
    try:
        tags = _tags(solver)
        logger.info("%s号招募位：收取后识别标签：%s", slot, "、".join(tags))
    except Conflict:
        solver._record(
            "recognition_failed", slot, "tags", "tag_region_selected_or_unreadable"
        )
        logger.warning("%s号招募位：已收取，未识别到完整标签", slot)
    solver.back()
    solver.wait_for_scene_stable(Scene.RECRUIT_MAIN)


def _rush(solver, item):
    slot = item["slot"]
    if button := _locate(solver, "recruit/recruit_done"):
        return _collect(solver, item, button)
    if not _locate(solver, "recruit/job_requirements"):
        raise Conflict("当前公招位没有正在进行的招募")
    if item.get("finish"):
        remaining = solver._observe_recruiting_slot()
        if not remaining or abs(time() + remaining - item["finish"]) > 30:
            raise Conflict("招募时间与记录不符，未使用加急许可")
    button = rush_button(solver.recog.img, solver.segments[slot][0])
    if not button:
        raise Conflict("未识别到立即招募按钮")
    actions.check_running(item)
    solver.tap(button)
    item["rush_dialog_open"] = True
    confirm = None
    for _ in range(4):
        confirm = confirm_rush(solver)
        if confirm:
            break
        solver.sleep(0.4)
    if not confirm:
        raise Conflict("未识别到加急许可确认框，未确认加急")
    actions.check_running(item)
    item.pop("rush_dialog_open")
    solver.tap(confirm)
    for _ in range(12):
        if solver.scene() == Scene.RECRUIT_MAIN and (
            done := _locate(solver, "recruit/recruit_done")
        ):
            actions.spent(item, "rush")
            solver._record("confirm_rush", slot)
            return _collect(solver, item, done)
        solver.sleep(0.5)
    raise Conflict("未确认加急结果，请核对游戏画面")


def _tags(solver):
    tags = solver.get_recruit_tag()
    if not tags or len(tags) != 5:
        raise Conflict("未能识别全部标签")
    solver._record(
        "observe_tags",
        solver.recruit_index,
        solver._tag_observations or tags,
        permit_count=solver.ticket_number,
    )
    return tags


def _refresh(solver, item):
    slot = item["slot"]
    button = solver.find("recruit/refresh")
    if not button:
        raise Conflict("没有可用的标签刷新次数")
    solver._record("request_refresh", slot)
    solver.tap(button)
    if not solver.wait_for_scene_stable(Scene.REFRESH_TAGS) or not (
        confirm := solver.find("recruit/refresh_comfirm")
    ):
        raise Conflict("未识别到刷新标签确认框")
    actions.check_running(item)
    solver.tap(confirm)
    if not solver.wait_for_scene_stable(Scene.RECRUIT_TAGS):
        raise Conflict("未确认刷新结果，请核对游戏画面")
    solver._record("confirm_refresh", slot)
    actions.spent(item, "refresh")
    if item.get("entry_id"):
        recruitment_manual.mark_stale(item["entry_id"], "tag_group_changed")
    solver.sleep(0.6)
    _tags(solver)
    _return_after_refresh(solver)


def _return_after_refresh(solver):
    """刷新次数与新标签分开核对，标签未读全时仍需更新次数。"""
    solver.back()
    if solver.wait_for_scene_stable(Scene.RECRUIT_MAIN):
        solver._observe_refresh_stock()


def _hire(solver, item, tags):
    slot = item["slot"]
    if not solver.ticket_number:
        raise Conflict("招聘许可不足")
    if item.get("manual_id"):
        entry = recruitment_manual.get_queued_for_slot(slot)
        if (
            not entry
            or entry["id"] != item["manual_id"]
            or entry["selected_tags"] != item["tags"]
        ):
            raise Conflict("手动选择已变化")
        solver._manual_entries[slot] = entry
        solver._apply_manual_choice(tags)
        choice = solver.agent_choose.get(slot)
        if not choice or choice["tags"] != item["tags"]:
            raise Conflict("所选组合已变化")
    else:
        choice = actions.hire_choice(item["tags"], item["minutes"])
    solver.tags[slot] = tags
    solver._awaiting_recruit_main = False
    choice["action"] = item
    solver.agent_choose[slot] = choice
    # 复用原有标签、时长与开始招募识别。离开标签页或发出开始操作即停止循环。
    for _ in range(8):
        if solver.recruit_index != slot or solver.scene() != Scene.RECRUIT_TAGS:
            break
        solver._transition()
        if item.get("attempted") or solver.agent_choose.get(slot) is not choice:
            break
    if not choice["choosed"]:
        raise Conflict("未确认招募开始，请核对公招位")
    if not item.get("manual_id"):
        actions.spent(item, "hire")
    if item["rush"] or item.get("manual_id"):
        solver.recruit_index = slot
        _rush(solver, item)


def _check_slot(solver, item):
    """核对指定公招位。仅在收取请求看到完成按钮时收取，空位只读取标签。"""
    slot = item["slot"]
    tags = None
    if _locate(solver, "recruit/job_requirements"):
        remaining = solver._observe_recruiting_slot()
        result = (
            f"正在招募，剩余 {timedelta(seconds=remaining)}"
            if remaining is not None
            else None
        )
    elif _locate(solver, "recruit/recruit_lock"):
        solver._record("observe_slot", slot, "locked")
        result = "未解锁"
    elif done := _locate(solver, "recruit/recruit_done"):
        if item["action"] == "collect":
            return _collect(solver, item, done)
        solver._record("observe_slot", slot, "completed")
        result = "招募完成，等待收取"
    elif button := _locate(solver, "recruit/begin_recruit"):
        solver.ticket_number = solver.get_ticket_number()
        solver._record(
            "observe_slot", slot, "available", permit_count=solver.ticket_number
        )
        if not solver.ticket_number:
            raise Conflict("没有招聘许可，未读取标签")
        actions.check_running(item)
        solver.tap(button)
        if not solver.wait_for_scene_stable(Scene.RECRUIT_TAGS):
            raise Conflict("未能打开标签")
        actions.check_running(item)
        try:
            tags = _tags(solver)
        except Conflict:
            solver._record(
                "recognition_failed", slot, "tags", "tag_region_selected_or_unreadable"
            )
            raise
        result = "空闲，标签为" + "、".join(tags)
    else:
        raise Conflict("未能识别公招位状态")
    # 只有确认公招位已不空闲，或完整读到了另一组标签，才移除旧的待选记录。
    if item.get("entry_id"):
        if tags is None:
            recruitment_manual.mark_stale(item["entry_id"], "slot_state_changed")
        elif set(tags) != set(item["original"]):
            recruitment_manual.mark_stale(item["entry_id"], "tag_group_changed")
    if result is None:
        raise Conflict("未能识别剩余时间")
    if tags is not None:
        solver.back()
        if not solver.wait_for_scene_stable(Scene.RECRUIT_MAIN):
            raise Conflict("未回到公开招募")
    if item["action"] == "collect":
        # 只更新观察结果。上次的收取请求不能留给下一轮招募。
        return "skipped"
    logger.info(
        "手动检查%s号公招位：%s", slot, result, extra={"log_group": "recruitment"}
    )


def _execute(solver, item):
    actions.check_running(item)
    solver.recruit_index = item["slot"]
    solver.scene_graph_navigation(Scene.RECRUIT_MAIN)
    if solver.scene() != Scene.RECRUIT_MAIN:
        raise Conflict("未进入公开招募")
    actions.check_running(item)
    stock = solver._observe_refresh_stock()
    if item["action"] == "check":
        return _check_slot(solver, item)
    if item["action"] == "collect":
        if done := _locate(solver, "recruit/recruit_done"):
            return _collect(solver, item, done)
        solver.recog.update()
        if solver.scene() != Scene.RECRUIT_MAIN:
            raise Conflict("未能确认公招位状态")
        actions.check_running(item)
        return _check_slot(solver, item)
    if item["action"] == "rush" and not item.get("manual_id"):
        return _rush(solver, item)
    button = _locate(solver, "recruit/begin_recruit")
    if not button:
        raise Conflict("公招位已不再空闲")
    if item["action"] == "refresh" and (not stock or stock["available"] < 1):
        raise Conflict("未确认可用的刷新次数")
    solver.ticket_number = solver.get_ticket_number()
    solver.tap(button)
    if not solver.wait_for_scene_stable(Scene.RECRUIT_TAGS):
        raise Conflict("未进入标签选择")
    tags = _tags(solver)
    if set(tags) != set(item["original"]):
        if item.get("manual_id") or item.get("entry_id"):
            recruitment_manual.mark_stale(
                item.get("manual_id") or item["entry_id"], "tag_group_changed"
            )
        raise Conflict("公招标签已变化，请重新选择")
    if item["action"] == "refresh":
        return _refresh(solver, item)
    _hire(solver, item, tags)


def run_actions(solver):
    touched = set()
    try:
        pending = actions.waiting()
    except (OSError, sqlite3.Error) as exc:
        logger.warning("公招操作队列暂不可用，跳过本次操作：%s", exc)
        return touched
    for action_id in pending:
        try:
            item = actions.claim(action_id)
        except (OSError, sqlite3.Error) as exc:
            logger.warning("公招操作读取失败，跳过其余操作：%s", exc)
            break
        if not item:
            continue
        touched.add(item["slot"])
        error = None
        skipped = False
        try:
            skipped = _execute(solver, item) == "skipped"
        except (MowerExit, DeviceRecoveryError):
            error = "执行中断，请核对公招位"
            raise
        except Conflict as exc:
            error = str(exc)
        except Exception:
            error = "公招操作未确认，请核对游戏画面"
            logger.exception("公招位 %s 操作失败", item["slot"])
        finally:
            try:
                actions.finish(item, error, skipped=skipped)
            except (OSError, sqlite3.Error) as exc:
                logger.warning("公招位 %s 操作结果保存失败：%s", item["slot"], exc)
        if error:
            logger.warning("公招位 %s：%s", item["slot"], error)
            scene = solver.scene()
            if item["action"] == "refresh" and scene == Scene.RECRUIT_TAGS:
                _return_after_refresh(solver)
            elif scene in (
                Scene.RECRUIT_TAGS,
                Scene.DOUBLE_CONFIRM,
                Scene.REFRESH_TAGS,
            ) or (item.get("rush_dialog_open") and scene == Scene.UNKNOWN):
                solver.back()
    return touched
