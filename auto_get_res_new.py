import json
import lzma
import os
import pickle
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from arknights_mower.utils.building_skill_data import (
    BUILDING_ROOM_NAMES,
    selection_sort_fields,
    write_building_skill_data,
)
from arknights_mower.utils.event_shop_data import write_event_shop_data
from arknights_mower.utils.furniture_data import (
    FURNITURE_DATA_PATH,
    write_furniture_data,
)
from arknights_mower.utils.image import loadimg, thres2
from arknights_mower.utils.operator_data import (
    OPERATOR_CATALOG_DATA,
    compile_operator_catalog,
    operator_profile,
    write_operator_catalog,
)
from arknights_mower.utils.overview_avatars import (
    AVATAR_DIR,
    avatar_patch,
    longer_names,
)
from arknights_mower.utils.res_version import (
    content_hash,
    package_file_paths,
    pick_latest_activity,
    pick_latest_gacha,
)
from build_font_subsets import (
    ROOM_SOURCE_SHA256,
    ensure_font_characters,
    source_font,
)
from build_mastery_panel_model import build_default_model

# 字体目录：生成期从 MowerFonts 检出读取（环境变量 MOWERFONTS_DIR），
# 未设置时回退到 ./ArknightsGameResource/fonts（本地手动放置/双击可用）。
FONTS_DIR = os.environ.get("MOWERFONTS_DIR", "./ArknightsGameResource/fonts")
ROOM_FONT_PATH = "./arknights_mower/fonts/NotoSansHans-Medium-room.otf"
ROOM_FONT_CHARSET = "./arknights_mower/fonts/room-charset.txt"


def 字体路径(文件名: str) -> str:
    """返回字体文件在字体目录下的完整路径。"""
    return os.path.join(FONTS_DIR, 文件名)


def 校验房间字体字符(干员列表):
    """Expand missing name glyphs from the matching original game font."""
    ensure_font_characters(
        "".join(干员列表),
        ROOM_FONT_PATH,
        ROOM_FONT_CHARSET,
        source_font("NotoSansHans-Medium.otf"),
        ROOM_SOURCE_SHA256,
    )


def 提取干员名图片(imgpath, 裁剪区域: int = 1, 模式: int = 1):
    """
    imgpath: 选人界面截图的路径，需要待提取干员处于最左侧；
    裁剪区域：1为左上，2为左下；
    模式：1为基建选择，2为训练室的训练位选择。
    保存到本地并手动重命名为干员名后可以用于训练模型。
    """
    # 只做两个裁剪区域，其他区域可能存在裁剪不准的问题
    pos = {
        "常规站": {"左上": (631, 488), "左下": (631, 909)},
        "训练室": {"左上": (578, 479), "左下": (578, 895)},
    }
    shape = {"常规站": (190, 32), "训练室": (180, 27)}
    img = Image.open(imgpath)
    站 = "常规站" if 模式 == 1 else "训练室"
    位置 = "左上" if 裁剪区域 == 1 else "左下"
    (x, y) = pos[站][位置]
    (w, h) = shape[站]
    img = img.crop((x, y, x + w, y + h))
    img.save("./arknights_mower/opname/unknown.png")


def write_overview_avatars(
    templates, characters, resource_root=Path("ArknightsGameResource")
):
    """按姓名模板重建歧义候选的头像，每位干员一张纵向排列的灰度图。"""
    candidates = set()
    for name in templates:
        if others := longer_names(name, templates):
            candidates.update({name} | others)
    table = resource_root / "gamedata/excel/skin_table.json"
    skins = json.loads(table.read_text("utf-8"))["charSkins"]
    variants = {name: set() for name in candidates}
    for skin in skins.values():
        char_id, avatar_id = skin["charId"], skin.get("avatarId")
        name = characters.get(char_id, {}).get("name")
        if name in candidates and avatar_id and avatar_id != char_id:
            variants[name].add(avatar_id)
    public = Path("ui/public")
    directory = public / AVATAR_DIR
    directory.mkdir(parents=True, exist_ok=True)
    for name, ids in sorted(variants.items()):
        default = public / "avatar" / f"{name}.webp"
        with Image.open(default) as image:
            patches = [avatar_patch(np.asarray(image.convert("L")))]
        for avatar_id in sorted(ids):
            path = resource_root / "avatar" / f"{avatar_id}.png"
            if not path.is_file():
                print(f"进驻总览缺少{name}的头像：{avatar_id}")
                continue
            with Image.open(path) as image:
                gray = np.asarray(
                    image.convert("L").resize((96, 96), Image.Resampling.LANCZOS)
                )
            patches.append(avatar_patch(gray))
        image = Image.fromarray(np.vstack(patches))
        image.save(directory / f"{name}.webp", "WEBP", lossless=True)
    for old in directory.glob("*.webp"):
        if old.stem not in candidates:
            old.unlink()


class Arknights数据处理器:
    def __init__(self):
        self.当前时间戳 = datetime.now().timestamp()
        self.物品表 = self.加载json(
            "./ArknightsGameResource/gamedata/excel/item_table.json"
        )
        self.干员表 = self.加载json(
            "./ArknightsGameResource/gamedata/excel/character_table.json"
        )
        self.干员形态表 = self.加载json(
            "./ArknightsGameResource/gamedata/excel/char_patch_table.json"
        )
        self.技能表 = self.加载json(
            "./ArknightsGameResource/gamedata/excel/skill_table.json"
        )
        self.抽卡表 = self.加载json(
            "./ArknightsGameResource/gamedata/excel/gacha_table.json"
        )
        self.关卡表 = self.加载json(
            "./ArknightsGameResource/gamedata/excel/stage_table.json"
        )
        self.活动表 = self.加载json(
            "./ArknightsGameResource/gamedata/excel/activity_table.json"
        )
        self.基建表 = self.加载json(
            "./ArknightsGameResource/gamedata/excel/building_data.json"
        )
        self.游戏变量 = self.加载json(
            "./ArknightsGameResource/gamedata/excel/gamedata_const.json"
        )
        # 仓库物品分类。MEMENTO(纪念品/纪念券，如温泉度假村体验券)是森空岛仓库 API
        # 会返回的物品，不放进白名单的话这些 id 不在 key_mapping，扫仓库时 KeyError。
        self.装仓库物品的字典 = {
            "NORMAL": [],
            "CONSUME": [],
            "MATERIAL": [],
            "MEMENTO": [],
        }

        self.所有buff = []

        self.限定十连 = self.抽卡表["limitTenGachaItem"]
        self.联动十连 = (
            self.抽卡表.get("linkageTenGachaItem")
            or self.抽卡表.get("linkageGachaItem")
            or []
        )
        self.普通十连 = self.抽卡表["normalGachaItem"]
        self.所有卡池 = self.限定十连 + self.联动十连 + self.普通十连

    def 加载json(self, file_path):
        with open(file_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def 添加物品(self):
        def 检查图标代码匹配(目标图标代码, 物品类型):
            匹配结果 = False
            for 池子限时物品 in self.所有卡池:
                if (
                    池子限时物品["itemId"] == 目标图标代码
                    and self.当前时间戳 > 池子限时物品["endTime"]
                ):
                    匹配结果 = True
                    break
            分割部分 = 目标图标代码.split("_")
            if len(分割部分) == 2 and 分割部分[0].endswith("recruitment10"):
                匹配结果 = True
            if len(分割部分) == 6 and int(分割部分[5]) < 2023:
                匹配结果 = True

            if len(分割部分) == 3 and 目标图标代码.startswith("uni"):
                匹配结果 = True

            if len(分割部分) == 3 and 目标图标代码.startswith("voucher_full"):
                匹配结果 = True
            if 目标图标代码 == "ap_supply_lt_60":
                匹配结果 = True
            抽卡 = self.抽卡表.get("gachaPoolClient", [])
            for 卡池 in 抽卡:
                if 卡池["LMTGSID"] == 目标图标代码 and self.当前时间戳 > int(
                    卡池["endTime"]
                ):
                    匹配结果 = True
            return 匹配结果

        self.物品_名称对 = {}

        if not os.path.exists("./ui/public/depot/EXP.webp"):
            png_image = Image.open("./ArknightsGameResource/item/EXP_PLAYER.png")
            png_image = png_image.resize((96, 96), Image.LANCZOS)
            png_image.save("./ui/public/depot/EXP.webp", "WEBP")
        for 物品代码, 物品数据 in self.物品表["items"].items():
            中文名称 = 物品数据.get("name", "")
            图标代码 = 物品数据.get("iconId", "")
            排序代码 = 物品数据.get("sortId", "")

            分类类型 = 物品数据.get("classifyType", "")
            物品类型 = 物品数据.get("itemType", "")

            源文件路径 = f"./ArknightsGameResource/item/{图标代码}.png"
            排除开关 = False
            排除开关 = 检查图标代码匹配(图标代码, 物品类型)
            if (
                分类类型 != "NONE"
                and 排序代码 > 0
                and not 排除开关
                and 分类类型 in self.装仓库物品的字典
            ):
                if os.path.exists(源文件路径):
                    目标文件路径 = f"./ui/public/depot/{中文名称}.webp"
                    self.装仓库物品的字典[分类类型].append([目标文件路径, 源文件路径])
                    if not os.path.exists(目标文件路径):
                        png_image = Image.open(源文件路径)
                        png_image = png_image.resize((96, 96), Image.LANCZOS)
                        png_image.save(目标文件路径, "WEBP")
                    templist = [物品代码, 图标代码, 中文名称, 分类类型, 排序代码]
                    self.物品_名称对[物品代码] = templist
                    self.物品_名称对[中文名称] = templist
                    print(f"复制 {源文件路径} 到 {目标文件路径}")
                else:
                    print(f"可以复制，但是未找到: {源文件路径}")
        with open(
            "./arknights_mower/data/key_mapping.json", "w", encoding="utf8"
        ) as json_file:
            json.dump(self.物品_名称对, json_file, ensure_ascii=False, indent=4)
        print()

    def 添加干员(self):
        for 干员代码, 干员数据 in self.干员表.items():
            if not 干员数据["itemObtainApproach"]:
                continue
            干员名 = 干员数据["name"]
            干员头像路径 = f"./ArknightsGameResource/avatar/{干员代码}.png"
            目标路径 = f"./ui/public/avatar/{干员数据['name']}.webp"
            print(f"{干员名}: {干员代码}")
            try:
                with Image.open(干员头像路径) as png_image:
                    png_image = png_image.resize((96, 96), Image.LANCZOS)
                    png_image.save(目标路径, "WEBP")
            except (OSError, ValueError) as ex:
                raise RuntimeError(f"干员头像生成失败：{干员名} ({干员代码})") from ex
        previous = Path(OPERATOR_CATALOG_DATA)
        order = (
            [
                record["charId"]
                for record in json.loads(previous.read_text("utf-8"))["operators"]
            ]
            if previous.is_file()
            else ()
        )
        version_file = Path("ArknightsGameResource/version")
        source_version = (
            version_file.read_text("utf-8").strip()
            if version_file.is_file()
            else "unknown"
        )
        write_operator_catalog(
            compile_operator_catalog(
                self.干员表,
                getattr(self, "基建表", {}),
                source_version,
                order=order,
            )
        )
        print()

    def 读取卡池(self):
        抽卡 = self.抽卡表.get("gachaPoolClient", [])
        卡池类型映射 = {
            "SINGLE": "单人池",
            "LIMITED": "限定池",
            "NORM": "普通池",
            "CLASSIC": "中坚池",
            "CLASSIC_ATTAIN": "跨年中坚池",
            "LINKAGE": "联动池",
            "ATTAIN": "跨年池",
            "FESCLASSIC": "中坚甄选",
        }

        for 项 in 抽卡:
            卡池名称 = 项.get("gachaPoolName")
            开始时间戳 = 项.get("openTime")
            结束时间戳 = 项.get("endTime")
            卡池类型代码 = 项.get("gachaPoolId")
            卡池出人 = 项.get("dynMeta")

            if self.当前时间戳 < 结束时间戳:
                卡池类型 = 卡池类型映射.get(卡池类型代码.split("_")[0], 卡池类型代码)
                if 卡池类型代码.split("_")[1] == "ATTAIN":
                    卡池类型 = "跨年中坚池"
                if 卡池名称 == "适合多种场合的强力干员":
                    卡池名称 = 卡池类型
                开始时间 = datetime.fromtimestamp(开始时间戳)
                结束时间 = datetime.fromtimestamp(结束时间戳 + 1)
                print("卡池名称:", 卡池名称)
                print("卡池类型:", 卡池类型)
                if 卡池类型 == "中坚池":
                    print(
                        卡池出人["main6RarityCharId"],
                        卡池出人["sub6RarityCharId"],
                        卡池出人["rare5CharList"],
                    )
                if self.当前时间戳 > 开始时间戳:
                    print("正在进行")
                    print("卡池结束时间:", 结束时间)
                else:
                    print("卡池开始时间:", 开始时间)
                    print("卡池结束时间:", 结束时间)
                print(卡池类型代码)
                print()

    def 读取活动关卡(self):
        关卡 = self.关卡表["stageValidInfo"]
        还未结束的非常驻关卡 = {
            键: 值
            for 键, 值 in 关卡.items()
            if 值["endTs"] != -1 and 值["endTs"] > self.当前时间戳
        }
        所有关卡 = []
        还未结束的非常驻关卡 = dict(sorted(还未结束的非常驻关卡.items()))
        zones = self.加载json("./ArknightsGameResource/gamedata/excel/zone_table.json")[
            "zones"
        ]
        story_review = {
            k: v["name"]
            for k, v in self.加载json(
                "./ArknightsGameResource/gamedata/excel/story_review_table.json"
            ).items()
        }
        activity_table = self.加载json(
            "./ArknightsGameResource/gamedata/excel/activity_table.json"
        )
        zoneToActivity = activity_table.get("zoneToActivity", {})
        activityBasicInfo = activity_table.get("basicInfo", {})
        retro_act_names = {}
        for _retro in self.加载json(
            "./ArknightsGameResource/gamedata/excel/retro_table.json"
        )["retroActList"].values():
            for _act in _retro.get("linkedActId", []):
                retro_act_names.setdefault(_act, _retro.get("name", ""))

        def _pick_text(*values):
            for value in values:
                if isinstance(value, str):
                    value = value.strip()
                    if value:
                        return value
            return ""

        def clean_zone_name(name):
            if not isinstance(name, str):
                return name
            return name.replace("·复刻", "").strip()

        def get_zone_name(zone_id):
            zone = zones.get(zone_id, {})
            return _pick_text(
                zone.get("zoneNameSecond"),
                zone.get("zoneNameFirst"),
                zone.get("zoneNameThird"),
                zone.get("zoneNameTitleCurrent"),
                zone.get("zoneNameTitleUnCurrent"),
                zone.get("zoneID"),
                zone_id,
            )

        def get_activity_name(activity_id):
            if not activity_id:
                return ""
            info = activityBasicInfo.get(activity_id, {})
            name = _pick_text(info.get("name"), info.get("id"))
            if not name:
                name = story_review.get(activity_id, "")
            if not name:
                name = retro_act_names.get(activity_id, "")
            return clean_zone_name(name or activity_id)

        for 键, 关卡窗口 in 还未结束的非常驻关卡.items():
            关卡代码 = self.关卡表["stages"][键]["code"]
            if 键.endswith("#f#"):
                关卡代码 += " 突袭"
            关卡名称 = self.关卡表["stages"][键]["name"]
            关卡掉落表 = self.关卡表["stages"][键]["stageDropInfo"][
                "displayDetailRewards"
            ]

            值 = self.关卡表["stages"][键]
            if (
                值["zoneId"] in zones
                and 值["levelId"]
                and any(part in story_review for part in 值["levelId"].split("/"))
            ):
                event_name = next(
                    (
                        story_review[part]
                        for part in 值["levelId"].split("/")
                        if part in story_review
                    )
                )
                所有关卡.append(
                    {
                        "id": 关卡代码,
                        "name": 关卡名称,
                        "drop": [
                            {k: _v for k, _v in _d.items() if k != "occPercent"}
                            for _d in 关卡掉落表
                        ],
                        "zoneId": 值["zoneId"],
                        "apCost": 值["apCost"],
                        "difficulty": 值["difficulty"],
                        "zoneNameSecond": clean_zone_name(event_name),
                        "subTitle": get_zone_name(值["zoneId"])
                        if 值["zoneId"] in zones
                        else "",
                        "stageType": 值["stageType"],
                        "endTs": 关卡窗口,
                    }
                )

        普通关卡 = self.关卡表["stages"]
        storylineStorySets = self.关卡表["storylineStorySets"]
        ssData = {}
        全部关卡排序信息 = []
        for k, v in storylineStorySets.items():
            if "ssData" in v and v["ssData"] and "reopenActivityId" in v["ssData"]:
                ssData[v["ssData"]["reopenActivityId"]] = v["ssData"]
            name = ""
            if v.get("mainlineData") and v["mainlineData"].get("zoneId"):
                zid = v["mainlineData"]["zoneId"]
                name = get_zone_name(zid)
            elif v.get("ssData") and v["ssData"].get("name"):
                name = v["ssData"]["name"]
            elif v.get("collectData") and v["collectData"].get("name"):
                name = v["collectData"]["name"]
            if not name and v.get("relevantActivityId"):
                name = get_activity_name(v["relevantActivityId"])
            if not name and v.get("ssData") and v["ssData"].get("reopenActivityId"):
                name = get_activity_name(v["ssData"]["reopenActivityId"])
            全部关卡排序信息.append(
                {
                    "name": name,
                    "sortByYear": v.get("sortByYear"),
                    "sortWithinYear": v.get("sortWithinYear"),
                }
            )

        for 键, 值 in 普通关卡.items():
            关卡代码 = 值["code"]
            关卡名称 = 值["name"]
            关卡掉落表 = None  # 值["stageDropInfo"]["displayDetailRewards"]
            关卡ZONE = 值["zoneId"]
            关卡AP = 值["apCost"]
            if 值["stageType"] == "MAIN" and 关卡ZONE in zones:
                所有关卡.append(
                    {
                        "id": 关卡代码,
                        "name": 关卡名称,
                        "drop": 关卡掉落表,
                        "zoneId": 关卡ZONE,
                        "apCost": 关卡AP,
                        "difficulty": 值["difficulty"],
                        "zoneNameSecond": clean_zone_name(get_zone_name(关卡ZONE)),
                        "stageType": 值["stageType"],
                    }
                )
            if 值["stageType"] == "DAILY":
                所有关卡.append(
                    {
                        "id": 关卡代码,
                        "name": 值["code"],
                        "drop": 关卡掉落表,
                        "zoneId": 值["zoneId"],
                        "apCost": 值["apCost"],
                        "difficulty": 值["difficulty"],
                        "zoneNameSecond": clean_zone_name(get_zone_name(值["zoneId"]))
                        if 值["zoneId"] in zones
                        else "",
                        "stageType": 值["stageType"],
                    }
                )
            elif 值["zoneId"] in zoneToActivity and 值["stageType"] == "ACTIVITY":
                activity_id = zoneToActivity[值["zoneId"]]
                activity_name = get_activity_name(activity_id)
                if not activity_name and activity_id in ssData:
                    activity_name = _pick_text(ssData[activity_id].get("name"))
                print(
                    值["zoneId"],
                    activity_id,
                    activity_name,
                )
                所有关卡.append(
                    {
                        "id": 关卡代码,
                        "name": 关卡名称,
                        "drop": 关卡掉落表,
                        "zoneId": 关卡ZONE,
                        "apCost": 关卡AP,
                        "difficulty": 值["difficulty"],
                        "zoneNameSecond": clean_zone_name(activity_name),
                        "subTitle": get_zone_name(关卡ZONE)
                        if 关卡ZONE in zones
                        else "",
                        "stageType": 值["stageType"],
                    }
                )
        if not any(关卡.get("id") == "Annihilation" for 关卡 in 所有关卡):
            所有关卡.insert(
                0,
                {
                    "id": "Annihilation",
                    "name": "剿灭",
                    "drop": [],
                    "zoneId": "Annihilation",
                    "apCost": 25,
                    "difficulty": "NORMAL",
                    "zoneNameSecond": "剿灭",
                    "subTitle": "",
                    "stageType": "UNKNOWN",
                    "endTs": -1,
                },
            )

        with open(
            "arknights_mower/data/stage_data_full.json", "w", encoding="utf-8"
        ) as f:
            json.dump(所有关卡, f, ensure_ascii=False, indent=2)
        with open("arknights_mower/data/stage_order.json", "w", encoding="utf-8") as f:
            json.dump(全部关卡排序信息, f, ensure_ascii=False, indent=4)

    def load_recruit_data(self):
        recruit_data = {}
        recruit_result_data = {
            4: [],
            3: [],
            2: [],
            1: [],
            -1: [],
        }
        # for 干员代码, 干员数据 in self.干员表.items():
        #     print(干员代码,干员数据)
        recruit_list = self.抽卡表["recruitDetail"].replace("\\n<@rc.eml>", "")
        recruit_list = recruit_list.replace("\\n", "")
        recruit_list = recruit_list.replace("\r", "")
        recruit_list = recruit_list.replace("★", "")
        recruit_list = recruit_list.replace("<@rc.eml>", "")
        recruit_list = recruit_list.replace("</>", "")
        recruit_list = recruit_list.replace("/", "")
        recruit_list = recruit_list.replace(" ", "\n")
        recruit_list = recruit_list.replace("--------------------", "")
        recruit_list = recruit_list.replace("<@rc.title>公开招募说明", "")
        recruit_list = recruit_list.replace("<@rc.em>※稀有职业需求招募说明※", "")
        recruit_list = recruit_list.replace(
            "<@rc.em>当职业需求包含高级资深干员，且招募时限为9小时时，招募必得6星干员",
            "",
        )
        recruit_list = recruit_list.replace(
            "<@rc.em>当职业需求包含资深干员同时不包含高级资深干员，且招募时限为9小时，则该次招募必得5星干员",
            "",
        )
        recruit_list = recruit_list.replace("<@rc.subtitle>※全部可能出现的干员※", "")
        recruit_list = recruit_list.replace("绿色高亮的不可寻访干员，可以在此招募", "")
        recruit_list = recruit_list.split("\n")

        profession = {
            "MEDIC": "医疗干员",
            "WARRIOR": "近卫干员",
            "SPECIAL": "特种干员",
            "SNIPER": "狙击干员",
            "CASTER": "术师干员",
            "TANK": "重装干员",
            "SUPPORT": "辅助干员",
            "PIONEER": "先锋干员",
        }

        for 干员代码, 干员数据 in self.干员表.items():
            干员名 = 干员数据["name"]

            if 干员数据["profession"] not in profession:
                continue

            if 干员名 in recruit_list:
                tag = 干员数据["tagList"]
                # 兼容稀有度字段：旧版 0-5 数字，新版 "TIER_x" 字符串。
                # 注意用局部变量，避免就地修改 self.干员表 导致后续 提取专精数据 二次 +1
                rarity = 干员数据["rarity"]
                if isinstance(rarity, str):
                    rarity = int(rarity.removeprefix("TIER_"))
                else:
                    rarity = int(rarity) + 1
                if len(干员名) <= 4:
                    recruit_result_data[len(干员名)].append(干员代码)
                else:
                    recruit_result_data[-1].append(干员代码)
                if rarity == 5:
                    tag.append("资深干员")
                elif rarity == 6:
                    tag.append("高级资深干员")

                if 干员数据["position"] == "MELEE":
                    tag.append("近战位")
                elif 干员数据["position"] == "RANGED":
                    tag.append("远程位")

                tag.append(profession[干员数据["profession"]])

                recruit_data[干员代码] = {
                    "name": 干员名,
                    "stars": rarity,
                    "tags": 干员数据["tagList"],
                }
                print(
                    "{} stars：{} tags:{}".format(干员名, rarity, 干员数据["tagList"])
                )
        print("载入公招干员数据{}个".format(len(recruit_data)))
        with open("./arknights_mower/data/recruit.json", "w", encoding="utf-8") as f:
            json.dump(recruit_data, f, ensure_ascii=False, indent=4)

        with open(
            "./arknights_mower/data/recruit_result.json", "w", encoding="utf-8"
        ) as f:
            json.dump(recruit_result_data, f, ensure_ascii=False, indent=4)

    def load_recruit_template(self):
        # !/usr/bin/env python3
        template = {}
        with open("./arknights_mower/data/recruit.json", "r", encoding="utf-8") as f:
            recruit_operators = json.load(f)

        font = ImageFont.truetype(字体路径("FZDYSK.TTF"), 120)
        print(len(recruit_operators))
        for operator in recruit_operators:
            im = Image.new(mode="RGBA", size=(1920, 1080))
            draw = ImageDraw.Draw(im)
            draw.text((0, 0), recruit_operators[operator]["name"], font=font)
            im = im.crop(im.getbbox())
            im = cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2GRAY)
            template[operator] = im

        with lzma.open("arknights_mower/models/recruit_result.pkl", "wb") as f:
            pickle.dump(template, f)

    def load_recruit_tag(self):
        with open("./arknights_mower/data/recruit.json", "r", encoding="utf-8") as f:
            recruit_agent = json.load(f)

        font = ImageFont.truetype(字体路径("SourceHanSansCN-Medium.otf"), 30)
        recruit_tag = ["资深干员", "高级资深干员"]
        recruit_tag_template = {}
        for x in recruit_agent.values():
            recruit_tag += x["tags"]
        recruit_tag = list(set(recruit_tag))
        for tag in recruit_tag:
            im = Image.new(mode="RGBA", color=(49, 49, 49), size=(215, 70))
            W, H = im.size
            draw = ImageDraw.Draw(im)
            _, _, w, h = draw.textbbox((0, 0), tag, font=font)
            draw.text(((W - w) / 2, (H - h) / 2 - 5), tag, font=font)
            recruit_tag_template[tag] = cv2.cvtColor(
                np.array(im.crop(im.getbbox())), cv2.COLOR_RGB2BGR
            )
        with lzma.open("./arknights_mower/models/recruit.pkl", "wb") as f:
            pickle.dump(recruit_tag_template, f)

    def load_recruit_resource(self):
        self.load_recruit_data()
        self.load_recruit_template()
        self.load_recruit_tag()

    def 训练仓库的knn模型(self, 模板文件夹, 模型保存路径):
        from skimage.feature import hog

        def 提取特征点(模板):
            模板 = 模板[40:173, 40:173]
            hog_features = hog(
                模板,
                orientations=18,
                pixels_per_cell=(8, 8),
                cells_per_block=(2, 2),
                block_norm="L2-Hys",
                transform_sqrt=True,
                channel_axis=2,
            )

            return hog_features

        def 加载图片特征点_标签(模板类型):
            特征点列表 = []
            标签列表 = []
            for [目标文件路径, 源文件路径] in self.装仓库物品的字典[模板类型]:
                模板 = cv2.imread(源文件路径)
                模板 = cv2.resize(模板, (213, 213))
                特征点 = 提取特征点(模板)
                特征点列表.append(特征点)
                标签列表.append(self.物品_名称对[目标文件路径[18:-5]][2])
            return 特征点列表, 标签列表

        def 训练knn模型(特征点列表, 标签列表):
            # 与运行时 vision_np.Knn1Model 对齐：X=特征矩阵, y=编码标签索引, classes=唯一类别名。
            # 复刻 sklearn KNeighborsClassifier(k=1, weights="distance") 的编码逻辑
            # （classes_=np.unique(labels), _y=np.searchsorted(classes_, labels)），
            # 使生成的模型能直接被 numpy 识别栈（vision_np.knn1_predict）读取。
            classes = np.unique(np.asarray(标签列表))
            X = np.asarray(特征点列表, dtype=np.float32)
            y = np.searchsorted(classes, 标签列表).astype(np.int64)
            return {"X": X, "y": y, "classes": classes}

        def 保存knn模型(模型, filename):
            with lzma.open(filename, "wb") as f:
                pickle.dump(模型, f)

        模板特征点, 模板标签 = 加载图片特征点_标签(模板文件夹)
        knn模型 = 训练knn模型(模板特征点, 模板标签)
        保存knn模型(knn模型, 模型保存路径)

    def 批量训练并保存扫仓库模型(self):
        self.训练仓库的knn模型("NORMAL", "./arknights_mower/models/NORMAL.pkl")
        self.训练仓库的knn模型("CONSUME", "./arknights_mower/models/CONSUME.pkl")
        # self.训练仓库的knn模型("MATERIAL", "./arknights_mower/models/MATERIAL.pkl")

    def 训练在房间内的干员名的模型(self):
        # 房间卡片使用游戏内 NotoSansHans-Medium；本字体按 agent.json
        # 字符集精简，位于仓库内以便重新生成模型。
        data = {}

        kernel = np.ones((12, 12), np.uint8)

        with open("./arknights_mower/data/agent.json", "r", encoding="utf-8") as f:
            agent_list = json.load(f)
        校验房间字体字符(agent_list)
        font = ImageFont.truetype(ROOM_FONT_PATH, 37)
        for operator in sorted(agent_list, key=lambda x: len(x), reverse=True):
            img = Image.new(mode="L", size=(400, 100))
            draw = ImageDraw.Draw(img)
            draw.text((50, 20), operator, fill=(255,), font=font)
            img = np.array(img, dtype=np.uint8)
            img = thres2(img, 200)
            dilation = cv2.dilate(img, kernel, iterations=1)
            contours, _ = cv2.findContours(
                dilation, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE
            )
            rect = [cv2.boundingRect(c) for c in contours]
            x0 = min(x for x, y, w, h in rect)
            y0 = min(y for x, y, w, h in rect)
            x1 = max(x + w for x, y, w, h in rect)
            y1 = max(y + h for x, y, w, h in rect)
            img = img[y0:y1, x0:x1]
            tpl = np.zeros((46, 265), dtype=np.uint8)
            h = min(img.shape[0], tpl.shape[0])
            w = min(img.shape[1], tpl.shape[1])
            tpl[:h, :w] = img[:h, :w]
            # cv2.imwrite(f"/home/zhao/Desktop/data/{operator}.png", tpl)
            data[operator] = tpl

        with lzma.open("arknights_mower/models/operator_room.model", "wb") as f:
            pickle.dump(data, f)

    def 训练选中的干员名的模型(self):
        data = {}

        kernel = np.ones((10, 10), np.uint8)

        with open("./arknights_mower/data/agent.json", "r", encoding="utf-8") as f:
            agent_list = json.load(f)
        校验房间字体字符(agent_list)
        font31 = ImageFont.truetype(ROOM_FONT_PATH, 31)
        font30 = ImageFont.truetype(ROOM_FONT_PATH, 30)
        font25 = ImageFont.truetype(ROOM_FONT_PATH, 25)
        font23 = ImageFont.truetype(ROOM_FONT_PATH, 23)
        font27 = ImageFont.truetype(ROOM_FONT_PATH, 27)
        for idx, operator in enumerate(agent_list):
            font = font31
            if not operator[0].encode().isalpha():
                if len(operator) == 7:
                    if "·" in operator:
                        # 带间隔号的七字姓名用 27 号字体放入卡片宽度。
                        font = font27
                    else:
                        font = font25
                elif operator == "Miss.Christine":
                    font = font23
                elif len(operator) == 6:
                    font = font30
            img = Image.new(mode="L", size=(400, 100))
            draw = ImageDraw.Draw(img)
            if operator == "Miss.Christine":
                x, y = 50, 20
                for i, char in enumerate(operator):
                    draw.text((x, y), char, fill=(255,), font=font)
                    char_width, char_height = font.getbbox(char)[2:4]
                    x += char_width - 1
            else:
                draw.text((50, 20), operator, fill=(255,), font=font)

            img = np.array(img, dtype=np.uint8)
            local_imgpath = f"arknights_mower/opname/{operator}.png"
            if os.path.exists(local_imgpath):
                with open(local_imgpath, "rb") as f:
                    img_data = f.read()
                img_array = np.frombuffer(img_data, np.uint8)
                img = cv2.imdecode(img_array, cv2.IMREAD_GRAYSCALE)
            img = thres2(img, 140)
            dilation = cv2.dilate(img, kernel, iterations=1)
            contours, _ = cv2.findContours(
                dilation, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE
            )
            rect = map(lambda c: cv2.boundingRect(c), contours)
            x, y, w, h = sorted(rect, key=lambda c: c[0])[0]
            img = img[y : y + h, x : x + w]
            tpl = np.zeros((42, 200), dtype=np.uint8)
            tpl[: img.shape[0], : img.shape[1]] = img
            # cv2.imwrite(f"/home/zhao/Desktop/data/{operator}.png", tpl)
            data[operator] = tpl

        with lzma.open("arknights_mower/models/operator_select.model", "wb") as f:
            pickle.dump(data, f)

        write_overview_avatars(data, self.干员表)

    def 训练训练室干员名的模型(self):
        data = {}

        kernel = np.ones((10, 10), np.uint8)

        with open("./arknights_mower/data/agent.json", "r", encoding="utf-8") as f:
            agent_list = json.load(f)
        校验房间字体字符(agent_list)
        font30 = ImageFont.truetype(ROOM_FONT_PATH, 30)
        font28 = ImageFont.truetype(ROOM_FONT_PATH, 28)
        font25 = ImageFont.truetype(ROOM_FONT_PATH, 25)
        font24 = ImageFont.truetype(ROOM_FONT_PATH, 24)
        for idx, operator in enumerate(agent_list):
            font = font30
            if not operator[0].encode().isalpha():
                if len(operator) == 7:
                    if "·" in operator:
                        font = font25  # 维娜·维多利亚的特殊字号
                    else:
                        font = font24  # 泰拉大陆调查团
                elif len(operator) == 6:
                    font = font28
            img = Image.new(mode="L", size=(400, 100))
            draw = ImageDraw.Draw(img)
            draw.text((50, 20), operator, fill=(255,), font=font)

            img = np.array(img, dtype=np.uint8)
            local_imgpath = f"arknights_mower/opname/{operator}_train.png"
            if os.path.exists(local_imgpath):
                with open(local_imgpath, "rb") as f:
                    img_data = f.read()
                img_array = np.frombuffer(img_data, np.uint8)
                img = cv2.imdecode(img_array, cv2.IMREAD_GRAYSCALE)
            img = thres2(img, 140)
            dilation = cv2.dilate(img, kernel, iterations=1)
            contours, _ = cv2.findContours(
                dilation, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE
            )
            rect = map(lambda c: cv2.boundingRect(c), contours)
            x, y, w, h = sorted(rect, key=lambda c: c[0])[0]
            img = img[y : y + h, x : x + w]
            tpl = np.zeros((42, 200), dtype=np.uint8)
            h = min(img.shape[0], tpl.shape[0])
            w = min(img.shape[1], tpl.shape[1])
            tpl[:h, :w] = img[:h, :w]
            data[operator] = tpl

        with lzma.open("arknights_mower/models/operator_train.model", "wb") as f:
            pickle.dump(data, f)

    def auto_fight_avatar(self):
        avatar_mapping = {}  # char_285_medic2 -> Lancet-2
        for name, data in self.干员表.items():
            # 跳过敌方陷阱（trap_），auto_fight 只识别玩家可部署的干员/召唤物
            if name.startswith("trap_"):
                continue
            avatar_mapping[name] = data["name"]
        avatar = {}  # Lancet-2 -> List[avatar image]
        avatar_path = "./ArknightsGameResource/avatar"
        for i in os.listdir(avatar_path):
            # i: char_285_medic2.png
            for j, k in avatar_mapping.items():
                # j: char_285_medic2
                # k: Lancet-2
                if i.startswith(j):
                    img = loadimg(os.path.join(avatar_path, i), True)
                    img = cv2.resize(img, None, None, 0.5, 0.5)
                    if k not in avatar:
                        avatar[k] = []
                    avatar[k].append(img)
                    break
        with lzma.open("./arknights_mower/models/avatar.pkl", "wb") as f:
            pickle.dump(avatar, f)

    def 获得干员基建描述(self):
        buff描述 = self.基建表["buffs"]
        buff_table = {}
        for buff名称, 相关buff in buff描述.items():
            buff_table[buff名称] = [
                相关buff["buffName"],
                相关buff["description"],
                相关buff["roomType"],
                相关buff["buffCategory"],
                相关buff["skillIcon"],
                相关buff["buffColor"],
                相关buff["textColor"],
            ]

        干员技能列表 = []

        name_key = 0
        for 角色id, 相关buff in self.基建表["chars"].items():
            干员技能字典 = {
                "key": 0,
                "name": "",
                "span": 0,
                "child_skill": [],
            }

            干员技能字典["name"] = self.干员表[角色id]["name"]

            skill_key = 0
            name_key += 1
            干员技能字典["key"] = name_key
            for item in 相关buff["buffChar"]:
                skill_level = 0

                if item["buffData"] != []:
                    for item2 in item["buffData"]:
                        干员技能详情 = {}

                        干员技能详情["skill_key"] = skill_key
                        干员技能详情["skill_level"] = skill_level
                        干员技能详情.update(
                            selection_sort_fields(buff描述[item2["buffId"]])
                        )
                        skill_level += 1
                        # 兼容精英阶段字段：旧版 0/1/2 数字，新版 "PHASE_x" 字符串
                        phase = item2["cond"]["phase"]
                        if isinstance(phase, str):
                            phase = phase.removeprefix("PHASE_")
                        干员技能详情["phase_level"] = (
                            f"精{phase} {item2['cond']['level']}级"
                        )
                        干员技能详情["skillname"] = buff_table[item2["buffId"]][0]
                        text = buff_table[item2["buffId"]][1]
                        pattern = r"<\$(.*?)>"
                        matches = re.findall(pattern, text)
                        ex_string = []
                        干员技能详情["buffer"] = False
                        干员技能详情["buffer_des"] = []
                        if matches:
                            干员技能详情["buffer"] = True
                            ex_string = list(
                                set([match.replace(".", "_") for match in matches])
                            )
                            ex_string.sort()
                            干员技能详情["buffer_des"] = ex_string
                            self.所有buff.extend(ex_string)

                        干员技能详情["des"] = text
                        房间类型 = buff_table[item2["buffId"]][2]
                        干员技能详情["roomType"] = BUILDING_ROOM_NAMES.get(
                            房间类型, 房间类型
                        )
                        干员技能详情["buffCategory"] = buff_table[item2["buffId"]][3]
                        干员技能详情["skillIcon"] = buff_table[item2["buffId"]][4]
                        干员技能详情["buffColor"] = buff_table[item2["buffId"]][5]
                        干员技能详情["textColor"] = buff_table[item2["buffId"]][6]

                        干员技能字典["child_skill"].append(干员技能详情)

                        干员技能详情 = []
                    干员技能字典["span"] = len(干员技能字典["child_skill"])
                skill_key += 1
            干员技能列表.append(干员技能字典.copy())
        干员技能列表 = sorted(干员技能列表, key=lambda x: -x["key"])
        # print(干员技能列表)
        write_building_skill_data(干员技能列表)

    def 取技能名(self, skill_id: str) -> str:
        """从 skill_table.json 取技能显示真名（levels[0].name）。"""
        info = self.技能表.get(skill_id, {})
        levels = info.get("levels") or []
        if levels:
            name = levels[0].get("name", "")
            if name:
                return name
        return ""

    def 提取专精数据(self):
        import time as _time

        from arknights_mower.utils.mastery_recommendation import (
            UNTRAINABLE_CHAR_IDS,
        )
        from arknights_mower.utils.mastery_rules import compile_training_data
        from arknights_mower.utils.workshop_rules import compile_workshop_data

        t0 = _time.time()

        characters = {}
        skill_count = 0
        skipped = 0

        # Amiya's Guard and Medic forms live in char_patch_table.patchChars,
        # not character_table. Keep their char_ids so each form retains its
        # own skill indices and mastery materials.
        all_characters = self.干员表 | self.干员形态表.get("patchChars", {})
        for char_id, char_info in all_characters.items():
            # Summons and rogue-only operators cannot enter training-room
            # mastery even when the game resources include skill definitions.
            if not char_id.startswith("char_") or char_id in UNTRAINABLE_CHAR_IDS:
                skipped += 1
                continue
            skills_raw = char_info.get("skills", [])
            if not skills_raw:
                skipped += 1
                continue

            has_any_upgrade = False
            skills = []

            for skill_def in skills_raw:
                level_up_cost_cond = skill_def.get("levelUpCostCond", [])
                if not level_up_cost_cond:
                    continue
                has_any_upgrade = True

                levels = []
                for entry in level_up_cost_cond:
                    level_up_cost = entry.get("levelUpCost", [])
                    lvl_up_time = entry.get("lvlUpTime", 0)
                    materials = [
                        {"id": mat["id"], "count": mat["count"]}
                        for mat in (level_up_cost or [])
                        if mat.get("type") == "MATERIAL"
                    ]
                    levels.append({"materials": materials, "time": lvl_up_time})

                skill_id = skill_def.get("skillId", "")
                skills.append(
                    {
                        "skillId": skill_id,
                        "name": self.取技能名(skill_id),
                        "levels": levels,
                    }
                )

            if not has_any_upgrade:
                skipped += 1
                continue

            # Some temporary operators have three placeholder mastery levels
            # with no materials and zero duration. They are not trainable.
            if not any(
                level["materials"] or level["time"]
                for skill in skills
                for level in skill["levels"]
            ):
                skipped += 1
                continue

            profile = operator_profile(char_info, char_id)
            characters[char_id] = {
                key: profile[key]
                for key in ("name", "rarity", "profession", "subProfessionId")
            } | {
                "skills": skills,
            }
            skill_count += len(skills)

        items = {}
        for item_id, item_info in self.物品表.get("items", {}).items():
            if item_info.get("classifyType") == "MATERIAL":
                item_rarity = item_info.get("rarity", 0)
                if isinstance(item_rarity, str):
                    item_rarity = int(item_rarity.removeprefix("TIER_"))
                else:
                    item_rarity = int(item_rarity) + 1
                items[item_id] = {
                    "name": item_info.get("name", item_id),
                    "icon": item_info.get("iconId", ""),
                    "rarity": item_rarity,
                }

        composite_path = (
            "./frontend-v2-plus-dev/src/static/json/material/composite_table.v2.json"
        )
        composite = {}
        if os.path.exists(composite_path):
            with open(composite_path, "r", encoding="utf-8") as f:
                composite_raw = json.load(f)
            for entry in composite_raw:
                if not entry.get("resolve", False):
                    composite[entry["itemId"]] = {
                        "name": entry.get("itemName", ""),
                        "rarity": entry.get("rarity", 0),
                        "pathway": [
                            {
                                "id": p["itemId"],
                                "name": p.get("itemName", ""),
                                "count": p.get("count", 1),
                            }
                            for p in entry.get("pathway", [])
                        ],
                    }
            print(f"  composite_table 读取完成 ({len(composite)} 合成配方)")
        else:
            print(f"  警告：未找到 {composite_path}，跳过合成路径提取")

        output = {
            "_meta": {
                "description": "专精推荐精简数据 - 由 auto_get_res_new.py 自动生成",
                "generated": _time.strftime("%Y-%m-%d %H:%M:%S"),
                "character_count": len(characters),
                "item_count": len(items),
                "skill_entry_count": skill_count,
                "composite_count": len(composite),
            },
            "characters": characters,
            "items": items,
            "composite": composite,
            "training": compile_training_data(all_characters, self.基建表),
            "workshop": compile_workshop_data(self.干员表, self.基建表),
        }

        from arknights_mower.utils.growth_data import compile_growth_data

        equipment = self.加载json(
            "./ArknightsGameResource/gamedata/excel/uniequip_table.json"
        )
        output["growth"] = compile_growth_data(
            all_characters,
            equipment,
            self.游戏变量,
            self.干员形态表.get("infos", {}),
        )

        output_path = "./arknights_mower/data/skill_data.json"
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        output["training"]["branchNames"] = {
            key: row["subProfessionName"]
            for key, row in equipment["subProfDict"].items()
        }
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(output, f, ensure_ascii=False, separators=(",", ":"))

        size_kb = os.path.getsize(output_path) / 1024
        elapsed = _time.time() - t0
        print(
            f"  干员数: {len(characters)}, 物品数: {len(items)}, 技能条目: {skill_count}, 合成配方: {len(composite)}, 跳过: {skipped}"
        )
        print(f"  输出: {output_path} ({size_kb:.0f} KB, {elapsed:.1f}s)")

    def buff转换(self):
        buff_table = {}
        pattern = r"<\$(.*?)>"

        for item in self.游戏变量["termDescriptionDict"]:
            matches = re.findall(
                pattern, self.游戏变量["termDescriptionDict"][item]["description"]
            )
            matches = [match.replace(".", "_") for match in matches]
            dict1 = self.游戏变量["termDescriptionDict"][item]
            dict1["buffer"] = []
            if item.startswith("cc") and matches:
                dict1["buffer"] = matches
            buff_table[item.replace(".", "_")] = dict1

        with open(
            "./ui/src/pages/basement_skill/buffer.json", "w", encoding="utf-8"
        ) as f:
            json.dump(buff_table, f, ensure_ascii=False, indent=2)

    def 添加基建技能图标(self):
        # 源目录和目标目录
        source_dir = "./ArknightsGameResource/building_skill"
        destination_dir = "./ui/public/building_skill"

        # 创建目标目录（如果不存在）
        os.makedirs(destination_dir, exist_ok=True)
        # 遍历源目录中的所有文件
        for root, dirs, files in os.walk(source_dir):
            for file in files:
                if file.endswith(".png"):
                    src_file_path = os.path.join(root, file)
                    # 修改文件扩展名为 .webp
                    dest_file_name = os.path.splitext(file)[0] + ".webp"
                    dest_file_path = os.path.join(destination_dir, dest_file_name)
                    if not os.path.exists(dest_file_path):
                        with Image.open(src_file_path) as img:
                            img.save(dest_file_path, "webp")
                        print(f"转换: {src_file_path} 到 {dest_file_path}")
                    else:
                        print(f"跳过: {dest_file_path} 已存在")

    def 获取加工站配方类别(self):
        配方类别 = {}
        种类 = set([])

        # 从基建表获取所有配方
        配方数据 = self.基建表.get("workshopFormulas", {})

        # 遍历所有配方
        for 配方ID, 配方信息 in 配方数据.items():
            # 从物品表获取配方产出物品的名称
            物品ID = 配方信息.get("itemId")
            物品名称 = self.物品表["items"].get(物品ID, {}).get("name", 物品ID)
            子类材料 = [
                self.物品表["items"].get(i["id"], {}).get("name")
                for i in 配方信息.get("costs")
            ]
            # 获取配方类型
            配方类型 = 配方信息.get("formulaType")
            种类.add(配方类型)
            # 添加到结果字典中
            # 会有重复
            if 物品名称 == "家具零件":
                物品名称 += "_" + 子类材料[0]
            配方类别[物品名称] = {
                "tab": formulaType[配方类型],
                "apCost": 配方信息.get("apCost") / 360000,
                "goldCost": 配方信息.get("goldCost"),
                "items": 子类材料,
                "output_name": self.物品表["items"][物品ID]["name"],
                "output_count": 配方信息["count"],
                "costs": {
                    self.物品表["items"][i["id"]]["name"]: i["count"]
                    for i in 配方信息["costs"]
                },
            }
        with open(
            "./arknights_mower/data/workshop_formula.json", "w", encoding="utf8"
        ) as json_file:
            json.dump(配方类别, json_file, ensure_ascii=False, indent=4)

    def 获取家具套装(self):
        write_furniture_data(FURNITURE_DATA_PATH, self.基建表)

    def generate_version_info(self):
        """生成资源包 version.json：res_version=日期+内容哈希，加 activity/gacha/last_updated。"""
        version_info = {
            "res_version": "",
            "last_updated": "",
            "activity": {},
            "gacha": {},
        }
        # last_updated：上游 yuanyan3060 仓库根 version 文件（管线拉到 ./ArknightsGameResource/version）
        version_file = "./ArknightsGameResource/version"
        if os.path.exists(version_file):
            with open(version_file, encoding="utf-8") as f:
                version_info["last_updated"] = f.read().strip()
        activity = pick_latest_activity(self.活动表)
        if activity:
            version_info["activity"] = activity
        gacha = pick_latest_gacha(self.抽卡表)
        if gacha:
            version_info["gacha"] = gacha
        date_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y.%m.%d")
        digest = content_hash(".", package_file_paths("."))
        version_info["res_version"] = f"v{date_str}-{digest[:7]}"
        with open("./arknights_mower/data/version.json", "w", encoding="utf-8") as f:
            json.dump(version_info, f, ensure_ascii=False, indent=2)
        print("生成 version.json,完成")


formulaType = {
    "F_SKILL": "技巧概要",
    "F_ASC": "芯片",
    "F_BUILDING": "基建材料",
    "F_EVOLVE": "精英材料",
}

# 提取干员名图片("./clst.png",1,2)

if __name__ == "__main__":
    数据处理器 = Arknights数据处理器()

    数据处理器.添加物品()  # 显示在仓库里的物品

    数据处理器.添加干员()

    数据处理器.读取卡池()

    数据处理器.读取活动关卡()

    zone_table = 数据处理器.加载json(
        "./ArknightsGameResource/gamedata/excel/zone_table.json"
    )
    write_event_shop_data(
        数据处理器.活动表,
        zones=zone_table["zones"],
        zone_windows=zone_table["zoneValidInfo"],
        stages=数据处理器.关卡表["stages"],
        items=数据处理器.物品表["items"],
        now=数据处理器.当前时间戳,
    )

    # 和 数据处理器.添加物品() 有联动 ， 添加物品提供了分类的图片位置
    数据处理器.批量训练并保存扫仓库模型()
    print("批量训练并保存扫仓库模型,完成")

    数据处理器.训练在房间内的干员名的模型()
    print("训练在房间内的干员名的模型,完成")

    数据处理器.训练选中的干员名的模型()
    print("训练选中的干员名的模型,完成")

    数据处理器.训练训练室干员名的模型()
    print("训练训练室干员名的模型,完成")

    # 数据处理器.auto_fight_avatar()  # 暂时停用：CreditFight 未接线、AutoFight 识别未启用，avatar.pkl 不进打包

    数据处理器.获得干员基建描述()

    数据处理器.buff转换()  # 所有buff描述,包括其他buff

    数据处理器.添加基建技能图标()

    数据处理器.load_recruit_resource()

    数据处理器.获取加工站配方类别()
    数据处理器.获取家具套装()

    数据处理器.提取专精数据()
    print("提取专精数据,完成")

    build_default_model()
    print("训练室面板姓名与技能模板,完成")

    数据处理器.generate_version_info()
    print("生成 version.json,完成")
