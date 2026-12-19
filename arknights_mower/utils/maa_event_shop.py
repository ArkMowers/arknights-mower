"""Select the current SS activity and interpret shop task outcomes."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StrictInt, model_validator

from arknights_mower import __rootdir__
from arknights_mower.data import stage_data_full
from arknights_mower.utils.resource_pkg import resource_pkg_path

SHOP_TASK = "SS@Store@Begin"
SHOP_SWIPE = "SS@Store@Swipe"
SHOP_PURCHASE = "SS@Store@PurchaseSelected"
SHOP_SWIPE_LIMIT = 10

# MAA 按名称包含关系匹配，干员名也会匹配该干员的信物。
RETURNING_OPERATORS = ("柏喙", "图耶", "埃拉托")

# 商品名称可能只显示时装名。往期时装不随原活动复刻，按商店期次登记。
SHOP_OUTFIT_NAMES = {
    ("act55side", 1793487600): ("淡金庆典", "遥乡之径"),
    ("act56side", 1796166000): ("未完成的礼物",),
}


@dataclass
class ShopTaskProgress:
    task_id: int
    swipes: int = 0
    plugin_scanning: bool = False
    scan_exhausted: bool = False
    finite_done: bool = False
    underfunded: bool = False
    finished: bool = False
    completed: bool = False

    def record(self, msg, details):
        if (
            self.finished
            or type(details.get("taskid")) is not int
            or details["taskid"] != self.task_id
            or details.get("taskchain") != "Custom"
        ):
            return
        if msg in (10000, 10002, 10004, 20000):
            self.finished = True
            self.completed = msg == 10002
            return
        if details.get("subtask") == "EventShopTask":
            if msg == 20001:
                self.plugin_scanning = True
                self.swipes = 0
            elif msg == 20002 and self.plugin_scanning:
                self.plugin_scanning = False
                self.scan_exhausted = self.swipes == SHOP_SWIPE_LIMIT
                self.swipes = 0
            return
        if details.get("subtask") != "ProcessTask":
            return
        inner = details.get("details")
        node = inner.get("task") if isinstance(inner, dict) else None
        if not isinstance(node, str):
            return
        first = details.get("first")
        if not node.startswith("SS@Store@") and first not in (
            [SHOP_TASK],
            [SHOP_SWIPE],
            [SHOP_PURCHASE],
        ):
            return
        node = node.removeprefix("SS@Store@")
        if msg == 20001 and (node == "ClickItem" or first == [SHOP_PURCHASE]):
            self.swipes = 0
            self.scan_exhausted = False
        elif msg == 20002:
            if node == "CheckUnlimited":
                self.finite_done = True
            elif node in ("Underfunded", "UnderfundedOCR") or (
                node == "Stop" and first == [SHOP_PURCHASE]
            ):
                self.underfunded = True
            elif node == "Swipe" and first == [
                SHOP_SWIPE if self.plugin_scanning else SHOP_TASK
            ]:
                self.swipes += 1
        elif (
            msg == 20003
            and not self.plugin_scanning
            and first == [SHOP_TASK]
            and node == "Swipe"
            and details.get("what") == "ExceededLimit"
            and inner.get("max_times") == self.swipes == SHOP_SWIPE_LIMIT
        ):
            self.scan_exhausted = True


class ChapterWindow(BaseModel):
    startTs: StrictInt = Field(gt=0)
    endTs: StrictInt = Field(gt=0)

    @model_validator(mode="after")
    def validate_window(self):
        if self.startTs >= self.endTs:
            raise ValueError("活动章节结束时间必须晚于开始时间")
        return self


class ShopNavigation(BaseModel):
    activity: str = Field(min_length=1, max_length=256)
    activity_id: str = Field(pattern=r"^act\d+(?:side|sre)$")
    entry_names: list[Annotated[str, Field(min_length=1, max_length=256)]] = Field(
        default_factory=list, max_length=16
    )
    chapters: dict[
        Literal["normal", "ex", "s"],
        Annotated[str, Field(min_length=1, max_length=256)],
    ] = Field(default_factory=dict)
    chapter_windows: dict[Literal["normal", "ex", "s"], ChapterWindow] = Field(
        default_factory=dict
    )
    start_ts: StrictInt = Field(ge=1)
    end_ts: StrictInt = Field(ge=1)
    reward_end_ts: StrictInt | None = None
    operator_token_names: list[Annotated[str, Field(min_length=1, max_length=128)]] = (
        Field(default_factory=list, max_length=16)
    )
    furniture_names: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        default_factory=list, max_length=64
    )
    token_ids: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_]+$")]] = Field(
        default_factory=list, max_length=16
    )
    token_icon_ids: list[Annotated[str, Field(pattern=r"^[A-Za-z0-9_]+$")]] = Field(
        default_factory=list, max_length=16
    )

    @model_validator(mode="after")
    def validate_window(self):
        if self.start_ts >= self.end_ts:
            raise ValueError("活动商店结束时间必须晚于开始时间")
        if self.reward_end_ts is not None and self.reward_end_ts < self.end_ts:
            raise ValueError("商店领取截止时间不能早于活动结束时间")
        return self


def activity_shops(now):
    path = resource_pkg_path("arknights_mower/data/event_shop.json")
    resources = json.loads(path.read_text("utf-8")) if path.is_file() else []
    if not isinstance(resources, list) or len(resources) > 128:
        raise ValueError("活动商店资源格式无效")
    entries = []
    for raw in resources:
        if not isinstance(raw, dict):
            raise ValueError("SS 活动信息格式无效")
        if "activity_id" not in raw:
            legacy = set()
            for stage in stage_data_full:
                window = stage.get("endTs")
                match = re.fullmatch(
                    r"(act\d+(?:side|sre))_zone\d+", stage.get("zoneId") or ""
                )
                if (
                    stage.get("zoneNameSecond") == raw.get("activity")
                    and stage.get("stageType") == "ACTIVITY"
                    and match
                    and isinstance(window, dict)
                    and type(window.get("startTs")) is int
                    and type(window.get("endTs")) is int
                ):
                    legacy.add((match[1], window["startTs"], window["endTs"]))
            if len(legacy) != 1:
                continue
            activity_id, start, end = next(iter(legacy))
            if (
                raw.get("start_ts") != start
                or type(raw.get("end_ts")) is not int
                or raw["end_ts"] < end
            ):
                continue
            raw = {
                **raw,
                "activity_id": activity_id,
                "start_ts": start,
                "end_ts": end,
                "reward_end_ts": raw.get("end_ts"),
            }
        entries.append(ShopNavigation.model_validate(raw))
    result = {}
    for item in entries:
        if item.start_ts <= now < item.end_ts:
            if item.activity in result:
                raise ValueError("活动商店资源存在重叠时段")
            result[item.activity] = item.model_dump(exclude_unset=True)
    return list(result.values())


def rerun_choices(now, shops):
    """首开和复刻共用活动编号。完整关卡表中，只有未结束的限时关卡保留时间窗。"""
    names = {}
    ends = {}
    for stage in stage_data_full:
        if stage.get("stageType") != "ACTIVITY":
            continue
        match = re.fullmatch(
            r"(act[0-9]+)(side|sre)_zone[0-9]+", stage.get("zoneId") or ""
        )
        if not match:
            continue
        key = match[1] + "sre"
        name = stage.get("zoneNameSecond")
        if name:
            names.setdefault(key, name)
        if match[2] == "sre":
            window = stage.get("endTs")
            end = window.get("endTs") if isinstance(window, dict) else None
            ends[key] = max(ends.get(key, 0), end if type(end) is int else 0)
    for shop in shops:
        key = shop["activity_id"]
        if key.endswith("sre"):
            names[key] = shop["activity"]
            ends[key] = shop["end_ts"]
    ended = {key for key, end in ends.items() if end <= now}
    return {
        "reruns": [
            {"id": key, "name": name, "end_ts": ends.get(key)}
            for key, name in names.items()
            if key not in ended
        ],
        "ended_reruns": sorted(ended),
        "now": now,
    }


def select_shop(manager, now):
    shops = activity_shops(now)
    if not shops:
        return None
    latest = max(shop["start_ts"] for shop in shops)
    current = [shop for shop in shops if shop["start_ts"] == latest]
    if len(current) != 1 or not weekly_plan_uses_activity(
        manager, current[0]["activity"]
    ):
        return None
    return current[0]


def weekly_plan_uses_activity(manager, activity):
    source = manager.get_active_plan_key()
    selected = set(manager._plan_stage_ids(manager.get_plan(source)))
    return any(
        stage.get("stageType") == "ACTIVITY"
        and stage.get("zoneNameSecond") == activity
        and (stage.get("id") or stage.get("code")) in selected
        for stage in stage_data_full
    )


def shop_identity(shop):
    return shop["activity_id"], shop["start_ts"]


def _product_source(shop, previous_shop):
    # 旧独立包仍决定商店和开放时间。只补充同一期且两个名称字段均未引入时的商品名。
    # 导航后清单被撤回时，不能重新启用旧包兼容逻辑。
    if any(
        field in entry
        for entry in (shop, previous_shop or {})
        for field in ("operator_token_names", "furniture_names")
    ):
        return shop
    path = Path(__rootdir__) / "data/event_shop.json"
    if path.is_file():
        for item in json.loads(path.read_text("utf-8")):
            if shop_identity(item) == shop_identity(shop):
                return ShopNavigation.model_validate(item).model_dump(
                    exclude_unset=True
                )
    return shop


def shop_params(conf, shop, *, previous_shop=None):
    keywords = list(conf.blacklist)
    if shop["activity_id"] in conf.rerun_blacklist:
        keywords.extend(["当期信物", "当期家具"])
    products = (
        _product_source(shop, previous_shop)
        if "当期信物" in keywords or "当期家具" in keywords
        else shop
    )
    groups = {
        "当期信物": products.get("operator_token_names"),
        "往期干员及信物": RETURNING_OPERATORS,
        "往期干员信物": [f"{name}的信物" for name in RETURNING_OPERATORS],
        "当期家具": products.get("furniture_names"),
        "当期皮肤": ["时装", "皮肤", *SHOP_OUTFIT_NAMES.get(shop_identity(shop), ())],
    }
    blacklist = []
    for keyword in keywords:
        names = groups.get(keyword, [keyword])
        if not names:
            return None
        blacklist.extend(names)
    return {
        "task_names": [SHOP_TASK],
        "params": {"event_shop": {"blacklist": list(dict.fromkeys(blacklist))}},
    }


def switch_after_shop(task, conf, manager):
    if (
        task["settings"] != conf.model_dump()
        or not conf.switch_source
        or task["source"] != conf.switch_source
        or not conf.enable
        or manager.get_active_plan_key() != task["source"]
        or manager.get_active_plan_revision() != task["revision"]
        or manager.get_activity_fallbacks().get(task["source"]) != task["target"]
        or not task["target"]
    ):
        return False
    return manager.set_active_plan(task["target"])
