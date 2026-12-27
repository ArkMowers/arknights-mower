import csv
import json
import os
from datetime import datetime
from threading import Lock

import orjson

from arknights_mower.data import key_mapping
from arknights_mower.solvers.record import save_inventory_counts
from arknights_mower.utils.config import atomic_write
from arknights_mower.utils.csv_utils import (
    EmptyDataError,
    append_dict_rows,
    read_csv_rows,
)
from arknights_mower.utils.log import logger
from arknights_mower.utils.path import get_path

# 已由森空岛库存返回的基础物品；未返回的消耗品、抽卡资源仍由游戏内扫描补充。
SKLAND_BASIC_ITEM_IDS = frozenset(
    {
        "3141",
        "4001",
        "3003",
        "4006",
        "STORY_REVIEW_COIN",
        "3105",
        "3401",
        "3133",
        "3132",
        "3131",
        "3114",
        "3113",
        "3112",
    }
)


EXCHANGE_ITEMS = ("采购凭证", "芯片助剂")


def _exchange_balances(items):
    return {name: items.get(name) for name in EXCHANGE_ITEMS}


def is_skland_only_item(name):
    entry = key_mapping.get(name)
    return entry is not None and entry[0] in SKLAND_BASIC_ITEM_IDS


def cloud_material_names():
    """Return local material names initialized by a Skland snapshot."""
    return tuple(
        name
        for name, entry in key_mapping.items()
        if name == entry[2] and entry[3] == "MATERIAL"
    )


def cloud_inventory_snapshot(payload):
    """Only a successful sync made by this version can replace local crafting counts."""
    observed_at = payload.get("_mower_inventory_observed_at", 0)
    items = payload.get("data", {}).get("items")
    if (
        not isinstance(observed_at, (int, float))
        or observed_at <= 0
        or not isinstance(items, list)
    ):
        return {}, 0
    # Skland supplies material inventory; basic/consumable categories are scanned
    # in-game. Never synthesize zero counts for those unreported categories.
    counts = dict.fromkeys(
        (name for name in cloud_material_names() if name not in EXCHANGE_ITEMS), 0
    )
    for item in items:
        entry = key_mapping.get(item["id"])
        if entry is not None:
            counts[entry[2]] = int(item["count"])
    return counts, observed_at


def restore_cached_inventory():
    """Reuse timestamped local files after sync failure without claiming a fresh scan."""
    import math

    from arknights_mower.solvers.record import restore_cached_inventory_counts
    from arknights_mower.utils.workshop_data import parse_roster, valid_inventory_items

    now = datetime.now().timestamp()

    def usable_time(timestamp):
        return (
            type(timestamp) in (int, float)
            and math.isfinite(timestamp)
            and 0 < timestamp <= now
        )

    latest = {}

    def remember(timestamp, counts, *, merged=False):
        if not usable_time(timestamp):
            return
        for name, count in counts.items():
            if name not in key_mapping:
                continue
            merged_marker = merged and (count is None or name in EXCHANGE_ITEMS)
            if not (merged_marker and count is None) and (
                type(count) is not int or count < 0
            ):
                continue
            name = key_mapping[name][2]
            if (
                name not in latest
                or timestamp > latest[name][0]
                or (merged_marker and timestamp == latest[name][0])
            ):
                latest[name] = (timestamp, count)

    path = get_path("@app/tmp/cultivate.json")
    try:
        with open(path, encoding="utf-8") as stream:
            payload = json.load(stream)
        parse_roster(payload)
        items = payload["data"].get("items")
        if not valid_inventory_items(items):
            raise ValueError("缓存库存格式无效")
        counts, timestamp = cloud_inventory_snapshot(payload)
        remember(timestamp, counts)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, KeyError):
        logger.warning("仓库扫描: 森空岛本地缓存不可用，保留现有库存")
    for filename in ("depotresult.csv", "depotmerged.csv"):
        for timestamp, row in _读取历史行(get_path(f"@app/tmp/{filename}")):
            counts = _快照物品(row)
            if counts is not None:
                remember(timestamp, counts, merged=_完整库存标记(row))
    snapshots = [
        (timestamp, {name: count})
        for name, (timestamp, count) in latest.items()
        if count is not None
    ]
    restored = restore_cached_inventory_counts(snapshots)
    if snapshots:
        cached_at = datetime.fromtimestamp(max(at for at, _ in snapshots)).isoformat(
            timespec="seconds"
        )
        logger.warning(
            "仓库扫描: 沿用本地库存，缓存记录时间 %s，补充 %s 项缺失读数",
            cached_at,
            len(restored),
        )
    else:
        logger.warning("仓库扫描: 沿用本地库存，无可用的带时间缓存，缺失数量仍为未知")
    return restored


def 折算抽数(合成玉数量, 寻访凭证数量, 源石数量, 源石碎片, 土数量):
    """把仓库物料折算成四档寻访抽数，返回 {档位: 抽数}。

    口径：600 合成玉一抽；1 至纯源石 = 180 合成玉（0.3 抽）；源石碎片 2 片算一抽
    （20 合成玉）；固源岩 2 块搓 1 碎片，再按碎片折算。寻访凭证按十连 ×10 并入。

    后端只有这一处换算：读取仓库的派生条目、读取仓库历史的回填都从这里出。前端在
    旧快照缺派生键时会按同一口径兜底（depot_inventory.js 的 fallbackDrawCount），
    但两边舍入并不等价——Python 的 round() 是银行家舍入，JS 的 Math.round() 遇 .5
    一律进位，同一份仓库能差出 0.1 抽，所以派生键在的时候前端一律以它为准。
    """
    基础 = 合成玉数量 / 600 + 寻访凭证数量
    含源石 = (合成玉数量 + 源石数量 * 180) / 600 + 寻访凭证数量
    含碎片 = (合成玉数量 + 源石数量 * 180 + int(源石碎片 / 2) * 20) / 600 + 寻访凭证数量
    待定碎片 = int(土数量 / 2)
    含固源岩 = (
        合成玉数量 + 源石数量 * 180 + int((源石碎片 + 待定碎片) / 2) * 20
    ) / 600 + 寻访凭证数量
    return {
        "玉+卷": round(基础, 1),
        "玉+卷+石": round(含源石, 1),
        "额外+碎片": round(含碎片, 1),
        "额外+碎片+土": round(含固源岩, 1),
    }


def _物品数量(items, name):
    """取物品数量，缺键或读不出来的值都按 0。"""
    try:
        return int(items.get(name, 0))
    except (TypeError, ValueError, OverflowError):
        return 0


def 折算库存抽数(items):
    """按 {物品名: 数量} 折算四档抽数（口径见 折算抽数），缺键按 0。

    读取仓库与读取仓库历史原本各拼一遍入参，"十连寻访凭证 ×10 并入"这种口径漏改
    一处，页面上的抽数卡片和历史趋势线就会各说各话，所以只留这一份拼法。
    """
    counts = 折算抽数(
        _物品数量(items, "合成玉"),
        _物品数量(items, "寻访凭证") + _物品数量(items, "十连寻访凭证") * 10,
        _物品数量(items, "至纯源石"),
        _物品数量(items, "源石碎片"),
        _物品数量(items, "固源岩"),
    )

    # Missing keys in older snapshots encode zero. Explicit null affects only
    # the tiers whose formula includes that item.
    for tier, source_count in zip(抽数档位, (3, 4, 5, 6)):
        if any(items.get(name, 0) is None for name in 抽数来源[:source_count]):
            counts[tier] = None
    return counts


# 派生档位的键名，供剔除旧值时引用；顺序与 折算抽数 的插入顺序一致（Python 3.7+
# 的 dict 保序，前端据此渲染档位按钮）。
抽数档位 = ("玉+卷", "玉+卷+石", "额外+碎片", "额外+碎片+土")

# 参与抽数折算的原始物料。历史快照里这些键一个都没有时说明这次扫描没看到抽卡资源，
# 不能把四个档位当成 0 写进去（见 读取仓库历史）。
抽数来源 = ("合成玉", "寻访凭证", "十连寻访凭证", "至纯源石", "源石碎片", "固源岩")

# 合并库存快照：扫仓库认得出来的物品（基础物品/消耗品）之外，材料类只能靠森空岛同步
# 和本地数据库，那两条路都没有时间序列。这里每次扫描记一条"当前完整库存"，材料的走势
# 就从这个文件来；与 depotresult.csv 共用时间戳，读取时并成同一条快照。
_MERGED_HISTORY_REL = "@app/tmp/depotmerged.csv"

# 取用多少条、文件留多少条都由用户在设置里配（depot_history_limit / depot_history_keep）。
# 这里的两个数字只是防呆：配置写坏了也不至于一口气把整份历史吐给页面。
_历史条数兜底 = 3000
_历史条数上限 = 20000


def 历史条数(请求值=None):
    """这次取多少条快照：以用户配置为上限，请求参数只能在此之内再往下收。

    参数缺失、写坏、或者配置本身不是数字，都回落到配置值/兜底值，所以前端不用自己
    知道这个数——它不传参数，由服务端按设置决定。
    """
    from arknights_mower.utils import config

    配置值 = getattr(config.conf, "depot_history_limit", _历史条数兜底)
    try:
        上限 = int(配置值)
    except (TypeError, ValueError):
        上限 = _历史条数兜底
    上限 = max(1, min(上限, _历史条数上限))

    if 请求值 is None:
        return 上限
    try:
        值 = int(请求值)
    except (TypeError, ValueError):
        return 上限
    return max(1, min(值, 上限))


def 保留条数():
    """用户配置的历史文件保留条数；0（默认）表示不清理。"""
    from arknights_mower.utils import config

    try:
        值 = int(getattr(config.conf, "depot_history_keep", 0))
    except (TypeError, ValueError):
        return 0
    # 只挡负数：填大了只是"不清理"，不会误删
    return max(0, 值)


def _裁剪快照文件(path, 保留):
    """把一份快照 CSV 裁到最近 保留 条（表头保留）。整份重写，走 atomic_write。

    一行就是一条记录：Data 与标记列都是 json.dumps 出来的，换行会被转义，不会出现
    跨行的记录，所以按行裁剪是安全的。
    """
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            lines = f.readlines()
    except (OSError, UnicodeDecodeError) as error:
        logger.warning(f"仓库历史: 清理 {path} 失败，保持原样：{error}")
        return
    if len(lines) <= 保留 + 1:
        return
    header, body = lines[0], lines[1:]
    kept = [header, *body[-保留:]]
    # atomic_write 的临时文件是文本模式（newline 默认），写入的 \n 会被翻成平台换行；
    # 这里必须先把原换行去掉再加 \n，否则 Windows 上会叠成 \r\r\n。
    try:
        atomic_write(
            path, lambda f: f.writelines([line.rstrip("\r\n") + "\n" for line in kept])
        )
    except OSError as error:
        logger.warning(f"仓库历史: 重写 {path} 失败，保持原样：{error}")
        return
    logger.info(f"仓库历史: {os.path.basename(path)} 只保留最近 {保留} 条")


def 清理历史():
    """按设置把两份快照文件裁到最近 N 条，扫完仓库调用一次。

    写方是 append、读方按 (mtime, size) 缓存，所以这里整份替换：读方永远看不到半截
    文件，解析缓存也会因为 mtime/size 变化自动失效。
    """
    保留 = 保留条数()
    if 保留 <= 0:
        return
    for path in (get_path("@app/tmp/depotresult.csv"), _合并历史路径()):
        _裁剪快照文件(path, 保留)


def _合并历史路径():
    return get_path(_MERGED_HISTORY_REL)


def 记录合并快照(at, 物品):
    """把当前合并库存（森空岛 + 数据库 + 本次扫描）记一条带时间戳的快照。

    缺少读数的物品写入 null。芯片助剂和采购凭证保留显式零值，
    其他已确认的零值由读取端根据完整标记还原。
    """
    path = _合并历史路径()
    counts = _exchange_balances(物品)
    for name, count in 物品.items():
        if not isinstance(name, str):
            continue
        if count is None:
            counts[name] = None
            continue
        try:
            number = int(count)
        except (TypeError, ValueError, OverflowError):
            continue
        if number > 0:
            counts[name] = number
    # 表头与列序沿用两份历史文件共用的 Timestamp,Data,json；追加与首次写表头交给
    # csv_utils，别再手抄一遍"文件不存在就写表头"。
    append_dict_rows(
        path,
        {
            "Timestamp": int(at),
            "Data": json.dumps(counts, ensure_ascii=False),
            "json": json.dumps({"完整": True}, ensure_ascii=False),
        },
        fieldnames=["Timestamp", "Data", "json"],
    )


_快照行缓存 = {}
_快照行缓存锁 = Lock()


def _读取快照行(path):
    """分别缓存扫描和合并快照的 CSV 行，最多保留两个文件。"""
    key = os.path.abspath(path)
    with _快照行缓存锁:
        stat = os.stat(path)
        version = (stat.st_dev, stat.st_ino, stat.st_mtime_ns, stat.st_size)
        cached = _快照行缓存.get(key)
        if cached is not None and cached[0] == version:
            return cached[1]
        _, rows = read_csv_rows(path)
        if cached is None and len(_快照行缓存) == 2:
            del _快照行缓存[next(iter(_快照行缓存))]
        _快照行缓存[key] = (version, rows)
        return rows


def _快照时间(row):
    if len(row) < 2:
        return None
    try:
        return int(float(row[0]))
    except (TypeError, ValueError, OverflowError):
        return None


def _快照物品(row, *, loads=json.loads):
    try:
        payload = loads(row[1])
    except (TypeError, ValueError, OverflowError):
        return None
    if not isinstance(payload, dict) or "还未开始过扫描" in payload:
        return None
    return payload


def _解析快照行(row):
    """返回秒级时间戳和物品字典，跳过损坏的记录和占位行。"""
    at = _快照时间(row)
    if at is None:
        return None
    payload = _快照物品(row)
    return (at, payload) if payload is not None else None


def 最后有效快照(rows):
    """从后往前找最后一条既有时戳又有物品字典的扫描记录，返回 (秒级时戳, 物品字典)。

    两个写入方都是 append 模式，掉电或磁盘满会在文件尾部留下半行。旧代码直接读
    depotinfo[-1]，一行坏数据就能让 /depot/readdepot 整个 500，而这页其实只需要一条
    能用的记录。找不到时返回 (None, None)，调用方按"还没有历史"处理。
    """
    for row in reversed(rows or []):
        parsed = _解析快照行(row)
        if parsed is None:
            continue
        return parsed
    return None, None


def 读取仓库(记录快照时刻=None):
    """读当前库存并返回页面要的分类结构。

    记录快照时刻 只有扫仓库那条路会传：那时才顺手把"当前完整库存"记一条带时间戳的
    快照（见 记录合并快照）。仓库页本身会频繁调用这里，默认不传就不会一直追加记录。
    """
    path = get_path("@app/tmp/cultivate.json")
    if not os.path.exists(path):
        创建json()
    with open(path, "r", encoding="utf-8") as f:
        cloud_snapshot = json.load(f)
    cloud_counts, cloud_at = cloud_inventory_snapshot(cloud_snapshot)
    物品数量 = cloud_snapshot["data"]["items"]
    新物品1 = {}
    for item in 物品数量:
        if int(item["count"]) == 0:
            continue
        entry = key_mapping.get(item["id"])
        if entry is None:
            # 活动/新素材 id 不在本地 key_mapping（资源包 vs 内置数据可能不同步），
            # 跳过而不是让整个扫描 KeyError。
            logger.warning(f"仓库扫描: 忽略未知物品 id {item['id']}")
            continue
        新物品1[entry[2]] = int(item["count"])

    csv_path = get_path("@app/tmp/depotresult.csv")
    if not os.path.exists(csv_path) or os.path.getsize(csv_path) == 0:
        创建csv()

    # 读取CSV文件（按 mtime/size 缓存，扫描写入后自动失效）
    try:
        depotinfo = _读取快照行(csv_path)
    except (EmptyDataError, OSError, UnicodeDecodeError, csv.Error) as error:
        # 文件被别的编辑器存成 GBK、或写入中途被截断时，当前库存仍然要能打开，
        # 不能因为历史这一侧坏掉就让整页进错误态。
        logger.warning(f"仓库扫描: 读取 {csv_path} 失败，按无历史处理：{error}")
        depotinfo = []

    # 取出最后一条可用记录中的物品信息并进行合并
    最后一行时刻, 最后一行物品 = 最后有效快照(depotinfo)
    if 最后一行物品 is None:
        logger.warning("仓库扫描: 没有可用的历史快照，仅使用本次扫描结果")
        最后一行时刻 = int(datetime.now().timestamp())
        最后一行物品 = {}
    db_dict = {
        name: count
        for name, count in 最后一行物品.items()
        if name in key_mapping
        and is_skland_only_item(name)
        and type(count) is int
        and count >= 0
    }
    db_dict.update(新物品1)
    time = 最后一行时刻
    # 旧库存行没有观测时间，从保留的扫描记录补回来源；部分扫描不清空未出现的物品。
    scanned_counts = {}
    scanned_observed_at = {}
    for row in depotinfo:
        parsed = _解析快照行(row)
        if parsed is None:
            continue
        at, counts = parsed
        if at <= 0:
            continue
        for name, count in counts.items():
            if (
                name not in key_mapping
                or is_skland_only_item(name)
                or type(count) is not int
                or count < 0
            ):
                continue
            name = key_mapping[name][2]
            if at >= scanned_observed_at.get(name, 0):
                scanned_counts[name] = count
                scanned_observed_at[name] = at
    db_dict.update(scanned_counts)

    display_fallbacks = {}
    db_dict = save_inventory_counts(
        db_dict,
        display_fallbacks=display_fallbacks,
        scanned_counts=scanned_counts,
        scanned_at=float(最后一行时刻),
        scanned_observed_at=scanned_observed_at,
        cloud_counts=cloud_counts,
        cloud_at=cloud_at,
        discard_unobserved=bool(scanned_observed_at),
        inventory_uid=str(cloud_snapshot.get("_mower_player", {}).get("uid", "")),
    )
    新物品 = {name: count for name, count in db_dict.items() if name in key_mapping}
    新物品json = {key_mapping[name][0]: count for name, count in 新物品.items()}
    sort = {
        "A常用": [
            "至纯源石",
            "合成玉",
            "寻访凭证",
            "十连寻访凭证",
            "龙门币",
            "赤金",
            "源石碎片",
            "高级凭证",
            "资质凭证",
            "招聘许可",
        ],
        "B经验卡": ["基础作战记录", "初级作战记录", "中级作战记录", "高级作战记录"],
        "C稀有度5": [
            "烧结核凝晶",
            "晶体电子单元",
            "D32钢",
            "双极纳米片",
            "聚合剂",
            "重相位对映体",
        ],
        "D稀有度4": [
            "提纯源岩",
            "改量装置",
            "聚酸酯块",
            "糖聚块",
            "异铁块",
            "酮阵列",
            "转质盐聚块",
            "切削原液",
            "精炼溶剂",
            "晶体电路",
            "炽合金块",
            "聚合凝胶",
            "白马醇",
            "三水锰矿",
            "五水研磨石",
            "RMA70-24",
            "环烃预制体",
            "固化纤维板",
            "手性屈光体",
            "聚能动力单元",
            "液化醚吸聚体",
        ],
        "E稀有度3": [
            "固源岩组",
            "全新装置",
            "聚酸酯组",
            "糖组",
            "异铁组",
            "酮凝集组",
            "转质盐组",
            "化合切削液",
            "半自然溶剂",
            "晶体元件",
            "炽合金",
            "凝胶",
            "扭转醇",
            "轻锰矿",
            "研磨石",
            "RMA70-12",
            "环烃聚质",
            "褐素纤维",
            "类凝结核",
            "电极单元",
            "液化高能气体",
        ],
        "F稀有度2": ["固源岩", "装置", "聚酸酯", "糖", "异铁", "酮凝集"],
        "G稀有度1": ["源岩", "破损装置", "酯原料", "代糖", "异铁碎片", "双酮"],
        "H模组": ["模组数据块", "数据增补仪", "数据增补条"],
        "I技能书": ["技巧概要·卷3", "技巧概要·卷2", "技巧概要·卷1"],
        "J芯片相关": [
            "重装双芯片",
            "重装芯片组",
            "重装芯片",
            "狙击双芯片",
            "狙击芯片组",
            "狙击芯片",
            "医疗双芯片",
            "医疗芯片组",
            "医疗芯片",
            "术师双芯片",
            "术师芯片组",
            "术师芯片",
            "先锋双芯片",
            "先锋芯片组",
            "先锋芯片",
            "近卫双芯片",
            "近卫芯片组",
            "近卫芯片",
            "辅助双芯片",
            "辅助芯片组",
            "辅助芯片",
            "特种双芯片",
            "特种芯片组",
            "特种芯片",
            "采购凭证",
            "芯片助剂",
        ],
        "K未分类": [],
    }
    classified_data = {}
    classified_data["K未分类"] = {}
    for category, items in sort.items():
        classified_data[category] = {
            item: {"number": None, "sort": key_mapping[item][4], "icon": item}
            for item in items
        }

    for key, value in (display_fallbacks | 新物品).items():
        if key not in key_mapping:
            continue
        found_category = False
        for category, items in sort.items():
            if key in items:
                classified_data[category][key] = {
                    "number": value,
                    "sort": key_mapping[key][4],
                    "icon": key,
                }
                found_category = True
                break
        if not found_category:
            # 如果未找到匹配的分类，则放入 "K未分类" 中
            classified_data["K未分类"][key] = {
                "number": value,
                "sort": key_mapping[key][4],
                "icon": key,
            }

    # 派生条目的 icon 用资源包里真实存在的图：经验卡合计用 EXP.webp，
    # 而不是「高级作战记录」（那是 B经验卡 分类下真实物料的图）。
    experience = [
        (classified_data["B经验卡"][item]["number"], per_record)
        for item, per_record in (
            ("基础作战记录", 200),
            ("初级作战记录", 400),
            ("中级作战记录", 1000),
            ("高级作战记录", 2000),
        )
    ]
    classified_data["B经验卡"]["全部经验（计算）"] = {
        "number": sum(count * value for count, value in experience)
        if all(count is not None for count, _ in experience)
        else None,
        "sort": 9999999,
        "icon": "EXP",
    }
    # 各分类的 物品名 → 数量 拍平成一张表再交给 折算库存抽数：抽数来源散在 A常用 /
    # K未分类 / F稀有度2 三个分类里，逐个点名取一次，就等于把折算的入参口径又抄一遍。
    数量表 = {
        name: entry["number"]
        for category in classified_data.values()
        for name, entry in category.items()
    }

    抽数 = 折算库存抽数(数量表)
    for 档位, 数值 in 抽数.items():
        classified_data["A常用"][档位] = {
            "number": 数值,
            "sort": 9999999,
            "icon": "寻访凭证",
        }

    # 合并库存包含信物，不包含页面派生条目。
    if 记录快照时刻 is not None:
        unobserved = {
            name for items in sort.values() for name in items if name not in 新物品
        }
        记录合并快照(
            记录快照时刻, 新物品 | dict.fromkeys(unobserved | display_fallbacks.keys())
        )

    return [
        classified_data,
        json.dumps(新物品json),
        str(datetime.fromtimestamp(int(time))),
    ]


def _读取历史行(path):
    """按文件顺序返回秒级时间戳和原始 CSV 行，读取物品时再解析 JSON。"""
    if not path or not os.path.exists(path) or os.path.getsize(path) == 0:
        return

    try:
        rows = _读取快照行(path)
    except (EmptyDataError, OSError, UnicodeDecodeError, csv.Error) as error:
        # UnicodeDecodeError 也要收：文件可能被别的编辑器存成 GBK，或写入中途被截断，
        # 让这点瑕疵把整个 /depot/history 变成 500 不值得。
        logger.warning(f"仓库历史: 读取 {path} 失败，按无历史处理：{error}")
        return

    for row in rows:
        at = _快照时间(row)
        if at is not None:
            yield at, row


def _完整库存标记(row):
    if len(row) < 3:
        return False
    try:
        标记 = json.loads(row[2])
    except (TypeError, ValueError):
        return False
    return isinstance(标记, dict) and 标记.get("完整") is True


def _解码历史物品(data):
    # 只加速扁平的物品表，嵌套数据沿用标准库的深度限制。
    if "[" in data or data.count("{") > 1:
        return json.loads(data)
    try:
        # 避免 CPython 把额外的 UTF-8 副本保留在缓存的 CSV 字符串上。
        payload = orjson.loads(data.encode("utf-8"))
    except (orjson.JSONDecodeError, UnicodeEncodeError):
        return json.loads(data)
    # orjson 会把超出 64 位范围的整数解析为浮点数，转回 int 前须从原文恢复精度。
    if isinstance(payload, dict) and any(type(v) is float for v in payload.values()):
        return json.loads(data)
    return payload


def _历史物品数量(counts, 完整):
    # 同秒合并后，数量已经是整数或完整快照的未知值时，直接使用本次合并的字典。
    if all(type(v) is int or (v is None and 完整) for v in counts.values()):
        return counts

    items = {}
    for name, count in counts.items():
        if not isinstance(name, str):
            continue
        if count is None and 完整:
            items[name] = None
            continue
        try:
            # 旧快照中的浮点数和整数字符串沿用原来的取整规则。
            items[name] = int(count)
        except (TypeError, ValueError, OverflowError):
            continue
    return items


def 读取仓库历史(limit=60):
    """读取仓库快照序列，供仓库页趋势使用。

    返回 [{at: 秒级时间戳, items: {物品名: 数量}, complete?: True}]，按时间升序，
    只保留最近 limit 条。两条记录线都不存在或全部损坏时返回 []，调用方不必判空。

    两条线：
    - depotresult.csv：每次扫仓库写一行，记录**识别到了什么**。识别模型只覆盖
      基础物品/消耗品，材料类（固源岩…）从来不在里面。
    - depotmerged.csv：每次扫描同时写一行**当前完整库存**（森空岛 + 数据库 + 扫描），
      材料就靠它进历史。缺少读数的物品保留空值，已确认的零值沿用快照压缩规则。

    两条线用同一个时间戳，这里按时间戳并成一条快照：不并的话两端物品集合对不上，
    材料与基础物品之间的差额永远算不出来。

    CSV 的 Data 列是全量快照（不是增量），相邻两条的差值就是这段时间的净变化；
    创建文件时写入的占位行 "还未开始过扫描" 必须排除，否则第一次真实扫描会相对它
    产生一整份假增量。

    每条快照的 items 会回填四个派生档位（玉+卷 … 额外+碎片+土）。CSV 里只存了原始
    物料，抽数得现算；在这里补上，前端就能直接读，不必自己再折算一遍，页面上的
    "折合寻访抽数" 卡片与趋势线也就不会因为舍入口径不同而对不上。

    部分快照只有这次扫描真的看到了抽卡物料（抽数来源）才回填：全都缺席时补 0 会被
    前端当成"这次扫描抽数为 0"，在环比里造出一次假的 −20 抽。完整快照不一样，
    没列出来就是 0，所以一律补算。
    """
    # 文件内可能乱序。同一秒先读扫描行，再按原顺序用合并行覆盖同名物品。
    rows_by_time = {}
    for at, row in _读取历史行(get_path("@app/tmp/depotresult.csv")):
        rows_by_time.setdefault(at, []).append((row, False))
    for at, row in _读取历史行(_合并历史路径()):
        rows_by_time.setdefault(at, []).append((row, True))

    snapshots = []
    for at in sorted(rows_by_time, reverse=True):
        counts = {}
        完整 = False
        for row, 合并行 in rows_by_time[at]:
            payload = _快照物品(row, loads=_解码历史物品)
            if payload is None:
                continue
            counts.update(payload)
            if 合并行 and _完整库存标记(row):
                完整 = True

        items = _历史物品数量(counts, 完整)
        if not items and not 完整:
            continue
        # 旧快照里可能残留上一版公式写下的同名键，无论这次算不算都要先剔掉：
        # 留着会被下一层当成"原始物料"，也会把上一版的值当成本次观测。
        for 档位 in 抽数档位:
            items.pop(档位, None)
        if 完整 or any(来源 in items for 来源 in 抽数来源):
            items.update(折算库存抽数(items))
        快照 = {"at": at, "items": items}
        if 完整:
            for name in EXCHANGE_ITEMS:
                items.setdefault(name, None)
            快照["complete"] = True
        snapshots.append(快照)
        if limit and len(snapshots) == limit:
            break

    snapshots.reverse()
    return snapshots


def 创建csv():
    path = get_path("@app/tmp/depotresult.csv")
    now_time = int(datetime.now().timestamp()) - 24 * 3600
    result = [
        now_time,
        json.dumps({"还未开始过扫描": 0}, ensure_ascii=False),
        json.dumps({"空": ""}, ensure_ascii=False),
    ]
    write_header = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        if write_header:
            writer.writerow(["Timestamp", "Data", "json"])
        writer.writerow(result)


def 创建json():
    path = get_path("@app/tmp/cultivate.json")
    a = {
        "code": 0,
        "message": "OK",
        "timestamp": "1719065002",
        "data": {"items": [{"id": "31063", "count": "0"}]},
    }

    def dump(f):
        json.dump(a, f)

    # 与 cultivate_depot.py 共用写点，原子写防撕裂（web 刷新线程并发）
    atomic_write(path, dump)
