# 当期 SS 活动更新

适用于 SS 活动更替、章节开放和活动商店导航维护。运行行为见 [Arknights Mower MAA 集成子系统说明](../../../../docs/subsystems/maa-integration.md#12-activity-shop-redemption)，资源格式见 [Arknights Mower 资源更新子系统说明](../../../../docs/subsystems/resource-update.md#activity-shop-resources)。终端自动识别活动入口，商店入口由导航代码按活动期次维护固定坐标。

## 固定输入

从同一固定的 [ArknightsGameData](https://github.com/Kengxxiao/ArknightsGameData) 提交读取国服 `zh_CN/gamedata/excel/`，记录仓库、commit 及各输入文件的 SHA-256。

| 输入 | 必需数据 | 用途 |
| --- | --- | --- |
| `activity_table.json` | `basicInfo` 的活动 ID、名称、`hasStage`、`templateShopId`、`startTime`、`endTime`、`rewardEndTime`；`zoneToActivity` | 识别当前开放且有商店的 SS，绑定章节，区分活动结束和奖励领取截止 |
| `zone_table.json` | `zones` 中所属区域的 ID、名称、章节顺序及 `zoneValidInfo` 中各区域的 `startTs` 和 `endTs` | 提供普通、EX、S 的章节名称和各自的开放时间，包含尚无关卡明细的章节 |
| `stage_table.json` | `stages` 的 `code`、`zoneId`、`stageDropInfo.displayDetailRewards`；生成完整关卡数据时仍保留有效期和掉落 | 关联实际关卡与章节，提取 `ACTIVITY_ITEM` 代币 ID |
| `item_table.json` | `items` 中代币对应的 `iconId` 和干员信物的 `name` | 查找复刻代币图标和信物名称 |
| `building_data.json` | `customData.furnitures` 中的名称、套装和获取途径 | 结合活动表的 `missionData` 核对商店家具 |
| MAA 物品资源 | 与代币 ID 或图标 ID 对应的 `resource/template/items/ID.png`，以及实际安装使用的增量资源 | 在终端定位活动代币图标 |

SS ID 识别沿用生成器中的 `act数字side` 和复刻 `act数字sre`。同时要求存在关卡和商店。新活动改变这些约定时，修正生成器和测试，不能将小游戏、签到或其他类型商店当成 SS。

生成前对照[活动商店资源约定](../../../../docs/subsystems/resource-update.md#activity-shop-resources)核对当期和下一期 SS。遇到预载更新时，检查同一资源包能否在活动开始前识别当期 SS，并在复刻开放后识别复刻 SS。商店奖励领取截止沿用 `rewardEndTime`。

## 提前准备活动导航和自动作业

预载表已提供活动普通关、代币、章节名称和开放时间时，一次生成当期和下一期的导航数据。即使 EX、S 关卡明细尚未公布，也可提前写入 `chapters` 和 `chapter_windows`。只要这些信息齐全且关卡编号能唯一确定开放中的活动，章节开放时无需再次更新资源。缺少章节开放时间时，不能用活动开始时间或商店截止时间代替。

- **活动导航** 用已收录的普通关核对关卡编号前缀。[关卡解析](../../../../arknights_mower/solvers/activity_navigation.py)优先检查关卡自身的开放时间。EX、S 关卡缺少本期明细时，即使保留了同编号的历史记录，也要按前缀匹配当前开放的 SS，再用目标章节的名称和开放时间判断能否进入。关卡明细和掉落只从实际游戏表生成。
- **自动作业** 可提前导入已有作业并核对[导航目标](../../../../arknights_mower/utils/maa_copilot.py)。作业中的关卡标识无法解析时，在导航关卡名中填写关卡编号。执行时按[大型任务入口导航](../../../../docs/subsystems/maa-integration.md#large-task-entry-navigation)核对关卡详情页编号，确认一致后才向 MAA 提交作业。
- **刷理智** 按[活动周计划](../../../../docs/subsystems/maa-integration.md#5-activity-weekly-plans)核对周计划和库存绑定建议。完整关卡表可以收录 EX、S、MO 和突袭关卡，这些关卡均不参与刷理智推荐。预载复刻与当期活动分别推荐普通材料关。

## 从客户端布局计算商店入口

1. 在同期客户端的活动首页 prefab 中，从商店入口的按钮绑定找到可点击节点（通常名为 `btn_shop`），记录所属容器。确认完整设计画布的宽高及其在屏幕中的显示区域。局部按钮组的尺寸只能作为线索，还需核对父级布局、画布缩放或实际画面。
2. 用[布局提取脚本](../scripts/extract_shop_layout.py)读取 AssetStudio 导出的资源列表和转储文件。传入 `--reference-size W H` 指定等比铺满屏幕的设计画布，节点名称不同时传入 `--button-name`。其余输入及参数见脚本的 `--help`，来源元数据的字段可参照[已保存的布局](../../../../arknights_mower/data/event_shop_layouts.json)中的 `source`。
3. 脚本沿父子层级解析锚点、轴心、尺寸、位移和缩放，输出 1920×1080 标准画面中的按钮矩形和中心 `button_centers`。以设计画面左上角为原点时，中心 `(x, y)` 的换算为 `(round(x * 1920 / W), round(y * 1080 / H))`。「星光集市」在 1280×720 设计画面中的中心约为 `(648, 637)`，换算为 `(972, 956)`。
4. 按活动 ID 和作战开始时间在 [`SHOP_ENTRANCE_POINTS`](../../../../arknights_mower/solvers/event_shop.py) 登记计算结果，并同步商店导航定向用例。若同一活动有多个布局，核对固定点在各布局的可点击范围内。画面含留白、裁切或运行时位移时，需取得实际内容区域的缩放和偏移，再投影到标准画面。复刻或布局变更时重新核对对应期次。

以下命令适用于设计画布为 1280×720 的活动。变量指向该期的输入文件、活动 ID 和 prefab 容器。用本次工作目录保存提取结果，输出中的按钮中心即为待登记的标准画面坐标。

```bash
python .agents/skills/mower-version-update/scripts/extract_shop_layout.py \
  --dump "$dump_dir" --asset-list "$asset_list" --container "$prefab" \
  --source-json "$source_json" --downloaded-asset "$bundle_zip" \
  --activity-table "$activity_table" --activity-id "$activity_id" \
  --confirm-text "$shop_title" --reference-size 1280 720 --output "$layout_output"
```

截图用于独立核对落点。记录验证时区分布局计算、截图对照和实际点击进入商店；计算结果与测试中的期望值一致，只能证明导航采用了登记的坐标。

## 生成导航数据

`auto_get_res_new.py` 调用 `write_event_shop_data` 生成 `arknights_mower/data/event_shop.json`。局部生成可在仓库根运行以下代码。

```python
import json
from pathlib import Path
from arknights_mower.utils.event_shop_data import write_event_shop_data

source = Path("/tmp/game")
activity = json.loads((source / "activity_table.json").read_text("utf-8"))
zone_table = json.loads((source / "zone_table.json").read_text("utf-8"))
stages = json.loads((source / "stage_table.json").read_text("utf-8"))["stages"]
items = json.loads((source / "item_table.json").read_text("utf-8"))["items"]
furnitures = json.loads((source / "building_data.json").read_text("utf-8"))[
    "customData"
]["furnitures"]
write_event_shop_data(
    activity,
    zones=zone_table["zones"],
    zone_windows=zone_table["zoneValidInfo"],
    stages=stages,
    items=items,
    furnitures=furnitures,
)
```

核对产物中的 `activity_id`、`activity`、`start_ts`、`end_ts`、`reward_end_ts`、`entry_names`、`chapters`、`chapter_windows` 和 `token_ids`，以及实际用于模板查找的 `token_icon_ids`。按商店兑换清单核对 `operator_token_names` 和 `furniture_names`，排除活动任务直接赠送的家具和家具零件。同步活动关卡的导航名称。`chapters` 使用 `normal`、`ex`、`s`。

按当期兑换清单核对可用活动代币兑换的时装，在 [`SHOP_OUTFIT_NAMES`](../../../../arknights_mower/utils/maa_event_shop.py) 中按活动 ID 和作战开始时间登记时装名。复刻活动单独核对。仅在采购中心销售的时装不登记。商店上架往期干员时，核对同一文件中的 `RETURNING_OPERATORS`，补齐干员名及界面帮助中的收录范围。

章节优先按实际关卡编号和区域关联分类。标准三区式 SS 的后续 EX、S 关卡可能尚未进入关卡表，但 `zone2`、`zone3` 的名称已经存在于区域表；生成器保留这两区的标题。逐期核对公告、区域表和实际菜单的对应关系。不同布局、同类多个区域或无法确认的分类不能靠名称猜测；完善解析后再以关卡编号前缀确认目标地图。

活动名称、区域名称和 OCR 文本统一去除全部空白再比较，包括首尾、内部空格、制表符和全角空白。例如复刻名称中的空格或 OCR 插入的空格不应让图片匹配的备用路径失效。入口提示只检测所属活动或章节名称关键词，不依赖引号和“已开放”等整句文案。

## 验证共用导航

`NavigationSolver` 的活动关卡导航和 `EventShopNavigation` 的商店导航共用 [`activity_navigation.py`](../../../../arknights_mower/solvers/activity_navigation.py) 定位活动首页。大型任务的自动作业在 Python 内部调用 `NavigationSolver.run(关卡编号)`，使用同一导航路径。

- 终端左侧搜索目标活动代币图标，点击检测到的位置。缺图或未匹配时回退名称关键词。复刻时核对代币物品 ID 和 `iconId`，并确认配置的 MAA 安装或增量资源含对应模板。
- 关卡导航进入活动后确认目标活动页面。普通、EX、S 章节进入后须出现对应关卡编号前缀；未解锁章节或错误地图不能算成功，也不能仅凭画面变化开始作业。
- 商店导航选中活动后，在 5 秒观察预算内确认活动首页。截图 I/O 和共享 OCR 使用剩余时间。进程内 OCR 的同步推理可能在截止后才返回，超时结果会被丢弃。新画面须同时显示目标活动名或章节名，以及「作战结束时间」，确认后点击该期次的固定坐标。背景动画可以继续播放。未登记坐标或首页确认失败时跳过兑换。商店页面同时确认关闭或兑换截止信息及商品库存、售罄或已拥有标记。只见到活动首页、代币数量或专有标题不能证明已经进入可兑换页面。
- MAA 的 `SS@Store@Begin` 负责标准当期活动商店的货架和支付流程，不能推定其他特殊商店也支持。Mower 仅在页面确认后提交该固定任务。黑名单与方案切换条件相互独立。

用同一份资源离线回放开放时间边界，分别检查章节导航和活动推荐。

1. 模拟 EX 关卡明细尚未发布的情况。在测试数据中保留 `DS` 普通关、「嬉闹惊梦」的章节名称和开放时间，先只移除带开放时间的 `DS-EX` 明细，保留同编号的历史记录，再移除全部 `DS-EX` 明细。分别用两份数据回放。开放前一秒和截止时刻均不能进入该章节，开放时刻应能将 `DS-EX-8` 解析到「嬉闹惊梦」。缺少章节开放时间或多个开放活动共用前缀时，确认程序不会猜测导航目标。
2. 对包含当期和预载复刻的关卡表，分别在当期开放期间和复刻接替当期时检查 `/stage/latest-activity` 及库存绑定建议。核对当期和预载复刻的普通材料关同时显示，绑定建议按活动分开，且不含特殊关卡。复刻开放后，检查复刻关卡的“预载”标记已移除。未切换方案时应保留已有绑定。自动切换成功并清理原方案的过期关卡后，检查原方案中包含这些关卡的一键绑定已一并删除，复刻绑定和手动规则仍保留。预先在周计划或库存规则中保存 `UR-4`、`UR-5`，交换预载记录和历史记录的顺序。检查 `/stage/inventory-rules` 在复刻开放前后均以装置和固源岩作为这两关各自的默认材料。

在项目环境中运行定向测试。

```bash
python -m pytest arknights_mower/tests/event_shop_generation_tests.py arknights_mower/tests/activity_navigation_tests.py arknights_mower/tests/activity_banner_navigation_tests.py arknights_mower/tests/maa_event_shop_tests.py arknights_mower/tests/maa_large_task_navigation_tests.py arknights_mower/tests/event_shop_defaults_tests.py
python -m pytest arknights_mower/tests/weekly_stage_tests.py arknights_mower/tests/maa_stage_inventory_tests.py
python -m pytest arknights_mower/tests/res_version_tests.py arknights_mower/tests/resource_version_tests.py
npm --prefix ui test -- src/configuration/tasks/tasks.test.js src/stores/maaProtocolSync.test.js
```

当前理智周计划须包含关卡数据中已收录的当期活动关卡，程序才进入商店导航。周计划只有尚未收录的 EX、S 关卡时，程序跳过商店。关卡导航可使用章节信息进入 EX、S。

覆盖没有 SS、预载后尚未开始、复刻开放切换、已经结束、只有其他类型活动、当前 SS 不在周计划、多个同期开启候选、代币位置与缩放变化、空白文本、错误地图和旧配置兼容。没有当期 SS 时断言不启动导航和 MAA 商店任务。

用户要求实机验证时，先确认目标实例及自动任务状态。固定 ADB 目标，仅验证活动首页、已开放章节和商店的进入结果，不因验证导航而购买商品或开始作战。未开放的 S 章记录为未进入，并用离线测试验证其正常分支。区分实际设备画面、离线识别和未验证的购买流程；不能把一次活动的成功扩大为所有活动均已实测。

## 打包与交付

沿用 MowerResource 的资源生成和发布流程，确认它使用包含本次生成器的版本。实际读取完整 ZIP，核对 `event_shop.json` 的活动、章节和代币数据，再用 `package_file_paths` 和 `content_hash` 复算归档摘要。局部更新主仓内置文件时同步 `data/version.json` 的内容摘要，保留日期前缀及其他来源字段。

交付固定输入版本与摘要、当前 SS 判定、章节和代币信息、实际归档检查、导航验证及未验证范围。仅请求更新技能不构成发布资源、部署软件或操作实例的授权；实际提交、发布和实机验证沿用用户当次要求。更新本技能后运行 `skill-creator` 的 `quick_validate.py` 和项目文档结构检查。
