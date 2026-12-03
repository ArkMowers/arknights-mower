# 字体生成模板核对（国服 Android 2.7.71）

核对使用从模拟器安装包的 `sharedassets0`～`sharedassets13` 和
`assets/font/` 提取的字体，以及 `building/[pack]room.ab`、
`building/ui/common/panel_building_char_select_plugin.ab` 与
`ui/pages/building_char_ctrl_page.ab` 中 Unity 预制体的 Text 和
`DynFontLoader` 字段。像素对照使用 2026-09-26 的 1080p 训练室截图。
这些静态资源给出字体选择、字号和布局参数；运行时的字体注册和渲染仍由
Unity UI `TextGenerator`/`DynFontLoader` 执行，不能把 Pillow 绘制视为
游戏渲染器的逐像素复刻。

## Mower 文字模板

| 生成函数 | 模型 | 当前字体 | 游戏资源核对 | 处理 |
| --- | --- | --- | --- | --- |
| `load_recruit_template` | `recruit_result.pkl` | `FZDYSK.TTF` 120px | 公招揭晓实图中「豆苗」「杰西卡」均正确匹配，分数 0.852、0.867 | 保留现有模板 |
| `load_recruit_tag` | `recruit.pkl` | `SourceHanSansCN-Medium.otf` 30px | 公招标签实图中五个标签均正确匹配，分数 0.940～0.980 | 保留现有模板 |
| `训练在房间内的干员名的模型` | `operator_room.model` | 游戏 `NotoSansHans-Medium` 子集 37px | 房间面板 `text_item_name` 使用 `DynFontLoader` 的 `NotoSansHans-Medium` | 一致 |
| `训练选中的干员名的模型` | `operator_select.model` | 游戏 `NotoSansHans-Medium` 子集，23～31px | 基建选人卡片 `text_name` 使用 `NotoSansHans-Medium`、字号 14、Best Fit；卡片 Canvas 缩放和模板预处理会改变最终像素 | 已替换字体，删除两名干员的截图覆盖 |
| `训练训练室干员名的模型` | `operator_train.model` | 游戏 `NotoSansHans-Medium` 子集，24～30px | 基建选人卡片同上；训练位卡片字号依界面有差异 | 已替换字体，删除两名干员的截图覆盖 |
| `build_mastery_panel_model.py` | `mastery_panel.model` | Source Han Sans 37px，间隔号改用游戏 Noto 子集 | 训练室 `text_item_name` 使用 `NotoSansHans-Medium`，原始字号 25、Best Fit，框宽 356.43；1080p 画面约 1.5 倍 | 修正间隔号字宽并移除分段补偿 |

`operator_select.model` 与 `operator_train.model` 中只有
`凯尔希·思衡托`、`维娜·维多利亚` 两个名字含 `·`。切换到游戏 Noto
字体后移除了旧的逐字偏移代码和四张实机截图覆盖。用删除前的四张截图复核，
新模型在选人、训练位分别取得 `凯尔希·思衡托` 0.819/0.849、
`维娜·维多利亚` 0.899/0.802 的正确识别分数；所有竞争名字最高不超过
0.468，均高于运行时 0.6 的命中门槛。另用日志中的两张完整选人页复核，
普通选人页 12 个姓名与原日志完全一致，训练位选人页 10 个槽位结果也完全一致。
字体子集的自动扩充和字符映射校验见
[资源模板字体契约](../docs/subsystems/software-update.md#7-resource-template-fonts)。

## 公招实图回放

2026-09-26 从正在运行的模拟器截取公开招募画面。第三槽尚未开始招募，
进入该槽后保存五个标签的画面；两个已经自然完成的招募槽提供结果画面。
回放沿用 `RecruitSolver` 的标签分块、`TM_CCORR_NORMED` 匹配，以及
结果画面的 220 二值化。裁图作为
`arknights_mower/tests/fixtures/recruit_*_20260926.png` 保存，并由
`recruit_font_template_tests.py` 检查。

| 画面 | 正确结果 | 分数 | 第二候选分数 |
| --- | --- | ---: | ---: |
| 标签第 1 格 | 近卫干员 | 0.940 | 0.887 |
| 标签第 2 格 | 医疗干员 | 0.944 | 0.886 |
| 标签第 3 格 | 爆发 | 0.973 | 0.873 |
| 标签第 4 格 | 生存 | 0.980 | 0.885 |
| 标签第 5 格 | 元素 | 0.967 | 0.885 |
| 招募结果 | 豆苗 | 0.852 | 0.651 |
| 招募结果 | 杰西卡 | 0.867 | 0.660 |

这两类现有模板在所得样本中有足够的正确候选领先分数，因此没有变更字体或模型。
APK 字体清单未发现 `FZDYSK.TTF` 同名字体，公招预制体也尚未定位；
实图回放能验证这些样本的识别效果，但不能据此断言游戏内部字体文件名称。

## 训练室的实测差异

`room.ab` 的 `panel_vault_training/panel_training/panel_items/text_item_name`
文本值初始为 `name`；它由训练室状态组件的 `_nameText` 指向。
同一节点的 `DynFontLoader._fontName` 是 `NotoSansHans-Medium`。
倒计时和计数分别使用 `JovannyLemonad-Bender`，字号 25 和 26。

游戏 Noto 的 `·` 横向 advance 是 574/1000 em；APK 的
`SourceHanSansCN-Medium.ttf` 是 2048/2048 em。按模型字号 37px，
分别为约 21px 和 37px。技能表中希腊字母只出现 `β` 与 `γ`；
它们在两字体中的字宽相同。症结是前面的间隔号使后缀整体右移，
而非游戏缺少 `γ` 字形。

实机 `[极境]支援号令·γ型` 画面中，Source Han 整词技能分数 0.704；
旧版分段补偿为 0.831；使用 Noto 间隔号和 Source Han 其余字形后，
整词分数 0.885，姓名分数 0.886。单独用 Noto 在 Pillow 中绘制，
由于栅格化差异，整词分数反而较低，因此模板保留已验证的 Source Han
字形，仅采用游戏的间隔号字形和字宽。`β` 尚无实机样本。

姓名与技能最低分均调至 0.70，技能领先第二候选的最低差值调至 0.10，
允许同一模板在其他截图中轻微波动时仍能命中。

## 字体资源

APK 的 Unity `sharedassets0`～`sharedassets13` 共含 19 个 `Font` 对象：
`NotoSansHans-Medium`、`Novecentowide-Medium`、
`Novecentowide-Normal`、`Novecentowide-Bold`、
`JovannyLemonad-Bender-Light`、`JovannyLemonad-Bender`、`AEwide`、
`RoHMinSinkStd-UB`、`OSWALD-MEDIUM`、`SourceHanSansCN-Heavy`、
`Nesatho`、`Dosis-Bold`、`Dosis-Regular`、`Arvo-Bold`、`ADDWB__`、
`方正特雅宋_GBK`、`GroovyScript`、`GroovyScriptExtrude`、
`OpenSans-Semibold`。APK 的 `assets/font/` 另含
`SourceHanSansCN-Medium.ttf` 和 `SourceHanSerifCN-Medium.ttf`。
这份清单不覆盖游戏后续下载的所有 AssetBundle。

反编译元数据可见 `DynFontLoader` 的 `_BindToRegistry`、`_AssignFont`
等方法和 `AbFontResourceRegistry` 的 `_ReloadFromConfig`，另有
`premain/abfontconfig` 资源路径。由于当前 IL2CPP 元数据头经过自定义处理，
尚未还原运行时资源映射与 Unity 字体栅格化的完整调用链；上述字体使用结论
来自预制体字段与截图匹配，而非对这些方法行为的推测。
