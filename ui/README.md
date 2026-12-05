# Mower Web UI

Mower 的 Vue 3 前端与 Python 后端同在本仓库。界面可运行在桌面 WebView 或浏览器中；开发时由 Vite 提供前端，连接正在运行的 Mower 后端。

## 任务配置与设置

默认分开的[任务配置](src/pages/TaskConfig.vue)与[设置](src/pages/Settings.vue)共用[配置页面容器](src/pages/Configuration.vue)。任务配置管理任务开关、执行时段和参数，设置管理设备连接、实例运行、账号与服务、界面及维护等选项。两页的内容可连续滚动，右侧导航定位任务或分类。“设置 → 界面 → 任务配置与设置合为一页”开启后，设置分类接在最后一项任务之后。内容区较窄时，可从顶部选择任务或分类。任务配置默认位于主侧栏的“运行日志”下方，设置固定在主侧栏底部。

多开管理器启动的实例由管理器配置连接和运行参数，可选择通用配置或逐实例独立配置。实例页面的显示范围、更新与维护显示开关及独立启动的区别见[受管理实例设置](../docs/subsystems/web-access.md#managed-device-configuration)。

设置 → 界面 → 版本显示中的“版本水印”切换后立即生效。隐藏前的提醒、确认输入和防止直接修改配置的凭据规则见[版本水印说明](../docs/subsystems/web-access.md#version-watermark)。实现入口为 [VersionWatermarkPreference.vue](src/components/VersionWatermarkPreference.vue)，组件测试为 [VersionWatermarkPreference.test.js](src/components/VersionWatermarkPreference.test.js)。

侧栏的分组、页面副本、固定区域和保存边界由 Arknights Mower Web 访问子系统说明中的[侧栏偏好](../docs/subsystems/web-access.md#sidebar-preferences)与[布局和编辑规则](../docs/subsystems/web-access.md#sidebar-layout-and-editing)维护。源码启动标识、软件渠道徽标、资源名称与随活动时间变化的颜色见[侧栏版本徽标规则](../docs/subsystems/web-access.md#sidebar-version-badges)；资源元数据来自[已安装资源](../docs/subsystems/resource-update.md#installed-resource-metadata)。

在设置 → 界面 → 版本显示中，“软件版本显示”选择版本号或版本类型，常驻预览标题旁的小型“版本类型语言”控件可切换中文或 English，默认使用 English。中文类型显示为“源码部署”“公测版”“开发版”“正式版”，沿用更新渠道的发布版本名称。预览徽标与侧栏共用这些选择，窄屏中的长版本号在节点内换行。保存失败时恢复原来的显示，并提供重试。完整行为见[软件版本徽标规则](../docs/subsystems/web-access.md#sidebar-version-badges)。

独立多开管理器通过原生桥接显示实例和进程状态，提供添加、启停、重命名、保存目录、实例配置和批量操作，界面由[多开管理器组件](manager/MowerManager.vue)提供。后端行为见[实例管理说明](../docs/subsystems/web-access.md#7-desktop-instance-manager)。软件与资源版本在 Mower 名称下方左对齐。桌面标题栏高 36px，侧栏收起后宽 64px。左侧菜单标签与实例信息使用 12px 字号、22px 行高，菜单按钮高 22px，均在标题栏内垂直居中。下拉菜单主文字为 12px，普通选项高 32px。侧栏导航图标在展开时为 20px，收起时为 22px；标题栏侧栏按钮的图标为 14px。HTML 窗口控件宽 46px、高 36px，图标与左侧按钮处于同一水平线，关闭按钮保留红色反馈。页面紧接标题栏底边，原生拖动区域也以 36px 为高度边界。pywebview 壳的外边线和圆角由 Windows 原生窗口管理器绘制；页面不为边线预留外侧空隙，底部延伸到窗口边缘。常规按钮和输入框的圆角半径为 8px，卡片、菜单和弹窗的半径更大。内核支持 `corner-shape`（Chromium 139 起）时，这些圆角改用超椭圆曲线，半径放大为两倍，弯曲段与直边衔接更平缓；圆形按钮、胶囊按钮和胶囊浮层仍画成圆弧。其他内核按原半径画圆弧。侧栏滚动边缘以模糊渐隐衔接固定区域。

点击“常用”“数据报表”“资料”或自建分组的标题，可以展开或收起组内页面。分组标题与 Mower 名称左对齐，组内页面和固定底部入口向右缩进。已展开分组的箭头在悬停标题或用键盘聚焦标题内按钮时显示；鼠标移开并点击组内页面后，箭头恢复隐藏。收起分组的箭头一直显示。“⋯”按钮在悬停、键盘聚焦或菜单打开期间显示，在触屏和移动端抽屉中一直显示；移动端按钮有独立的点击区域，下拉菜单按操作用途分隔。页面的“取消置顶”会将当前副本放回原分组；原位置已有同页副本时，该操作会禁用，悬停可查看原因。置顶页的“移除此入口”仅删除当前副本。

直接拖动页面可调整顺序或移动分组，拖动分组标题可调整分组顺序。鼠标移动至少 8px 即可开始拖动，触屏需先按住 180ms 再移动至少 8px；普通点击立即导航，开始拖动后才显示抓手光标。拖动时，整行页面或整个分组作为浮层跟随指针，列表保留占位，其他项目平滑让位。拖动页面期间，收起的分组暂时展开以便移入，松开后恢复原来的展开状态。拖动不打开页面，松开后再点击仍正常导航；标题旁的菜单可照常使用。

应用侧栏放不下全部内容时，滚动区域两端显示上下三角，点击可向对应方向滚动；到顶或到底时，对应三角变淡并停用。没有溢出时不显示三角。

养成计划顺序、MAA 周计划、干员和宿舍选择标签共用拖动浮层外观，排班编辑与干员心情报表使用整张卡片快照作为拖动预览。养成计划中进行中的专精保持锁定，设施交换和各列表的排序规则继续由对应组件处理。

选择分组标题旁的“⋯ → 添加页面”，勾选需要的页面后点击底部“添加”；按钮括号内显示已选数量。需要独立页面或更多布局操作时，打开“视图 → 编辑侧边栏”。

“编辑侧边栏”弹窗集中提供新建、重命名、解散分组。将页面直接拖到目标分组、“独立页面”或“置顶”区域，即可调整顺序和归属；拖动分组的排序图标可调整分组顺序。分组可以全部解散；需要重新开始时，在弹窗底部选择“恢复默认”。编辑器中的修改随操作保存，关闭窗口即可返回当前页面。

点击 WebUI 左上角带下拉箭头的 Mower 名称，即可打开菜单；悬停“连接”“档案”“视图”或“帮助”可展开对应选项，也可用键盘或触屏选择。菜单底部分隔显示当前实例名、设备名和可用端口。桌面自绘标题栏保留各菜单按钮，两种形式共用[菜单组件](src/components/AppMenuBar.vue)。macOS 保留左侧原生红黄绿窗口按钮，应用菜单继续显示在窗口内；原生按钮占位、缩放和拖动规则见 [Arknights Mower 桌面窗口子系统说明](../docs/subsystems/desktop-window.md)。实例窗口与普通浏览器均不提供内嵌实例管理或“实例”菜单，实例 HTTP 管理请求始终拒绝。“视图”可显示、隐藏侧边栏或打开编辑弹窗，折叠按钮用于切换图标栏；“帮助”提供反馈问题、文档、更新日志和关于。菜单入口与身份信息来源见[共用菜单规则](../docs/subsystems/web-access.md#shared-app-menus)。

“连接”菜单打开“设置 → 连接与启动”，该分类直接显示超时与重连等设备高级设置。“选择模拟器”显示连接操作，“连接设置”定位高级设置，“测试连接”执行现有只读检查并显示结果。任务运行或连接检查期间禁用测试；离开页面或切换配置后再次选择菜单项会重新定位，保留未保存的草稿。只读检查与保存边界遵循[设备控制说明](../docs/subsystems/device-control.md)。

“档案”菜单管理当前实例保存的多套设置与业务数据，提供新建、复制、重命名、切换及 ZIP 导入、导出。新建和复制时勾选沿用当前档案的内容；导入或切换时勾选保留当前的哪些内容。设备与游戏连接保持整组，其他设置、排班、库存、养成计划和历史按目录展开后分别选择。勾选项会写入目标档案，未应用的编辑器草稿在刷新时丢弃。切换前需停止任务并等待设备、更新操作结束；成功后刷新当前页面，且此次刷新不会自动开始任务。导出和重命名成功后不显示通知，错误及需要重新加载的提示继续保留。数据归属、失败恢复及接口边界见[已保存配置说明](../docs/subsystems/config-profiles.md)。

“设置 → 界面”集中管理主题与缩放、运行日志的显示、版本显示、节日装饰和桌面窗口；桌面窗口分组管理托盘及关闭、启动时的窗口行为。缩放滑块、当前比例或待应用比例与“应用”按钮放在同一行，点击“应用”后生效。“启动时窗口状态”控制下次打开桌面窗口时使用普通窗口、最大化窗口，或恢复上次状态。

显示主题可选亮色、暗色或跟随系统，默认仍为亮色。选择跟随系统后，界面随系统明暗变化，保存的选择保持“跟随系统”。

[运行日志](src/pages/Log.vue)在同一页面显示截图、任务列表和日志。默认布局下，桌面端日志区域宽度不小于 900px 时，截图位于右栏顶部，任务列表接在截图下方，日志占据左栏；较窄的窗口和移动端按截图、任务列表、日志的顺序上下排列。桌面日志区域宽度不小于 900px 时，如果启用了「今日任务」且 Mower 正在运行，日志上方的“今日”标签条列出“任务配置”中已启用且有游戏日记录的日常任务。图标和颜色区分已处理、已尝试和尚未完成。实时记录就绪后，页面有符合条件的任务才显示标签条。双栏布局在窄屏自动上下排列时，启用「今日任务」后，如果 Mower 正在运行且至少启用了一项支持游戏日记录的任务，可以点击“运行日志”标题，把日志输出区切换到“今日任务”视图。视图按行列出任务名称以及已处理、已尝试或未处理的状态。点击“今日任务”标题会回到原来的日志阅读位置。拖动截图下方的分隔条调整截图高度，右栏宽度随截图比例变化；任务列表的高度只在上下排列时可调整。启用「任务列表」且队列中有待执行任务时，列表保持透明背景，使用“时间”和“任务”两列，按后端顺序显示待执行时间、任务名称和房间安排。日志每行在左侧以浅色显示时间，日期只在每天第一行之前显示一次，INFO 级别不显示标签；复制时仍得到包含日期和级别的原始日志行。移动端截图按可用宽度等比铺开；矮屏可滚动内容，底部操作栏保持可见。桌面端在底部操作栏右侧显示日志开关，移动端点击「日志显示选项」打开同一组开关。可分别设置「任务列表」和「今日任务」，浏览器会记住两项选择。同组开关还包括「简洁日志」「预览截图」和「跟随最新日志」。新增任务说明位于新增任务对话框的任务类型旁。点击启动按钮旁的箭头可选择其他启动方式。上下排列时日志至少保留日志区域三分之一的高度（不低于 120px），恢复的截图和任务列表高度先缩小；截图行不超过截图按当前宽度等比显示的高度，下方不留空白。任务列表的滚动条较细，仅在指针悬停时显示；右栏布局下运行状态浮层限制在日志栏内，宽度不超过 440px。完整布局及手动调整规则见[运行日志规则](../docs/subsystems/web-access.md#task-configuration)。

从「视图 → 运行日志布局」或「设置 → 界面 → 运行日志 → 编辑布局」打开布局编辑器。在预览中拖动卡片，或聚焦卡片后用方向键调整位置，再点击「保存布局」。位置和窄屏显示规则见[运行日志布局](../docs/subsystems/web-access.md#running-log-layout)。

运行日志的显示选项可以从右下角或「视图」菜单打开。同一菜单也可以放大、缩小或恢复实际大小。各项的适用范围和快捷键见[共用菜单规则](../docs/subsystems/web-access.md#shared-app-menus)。

[基建报表](src/pages/report.vue)按日合并基报、合成玉与贸易订单记录，显示折算收益、订单分布、合成玉和逐日明细；原“贸易订单分析”页面并入该页，旧地址 `/record/trading_analysis` 重定向到 `/record/report`。页面中的正负变化采用 A 股配色：上涨显示红色，下跌显示绿色。页头右上角可切换“标准”和“股票”显示模式；股票模式占满内容区并收起标准页头，顶栏切换图表、板块热力与行情列表视图，并提供基建收益与已记录订单质量两个指标；收益支持每日走势、周 K 和月 K，订单支持 1 小时、4 小时和日 K。同时提供统计区间、刷新、返回标准和全屏入口，“工具”菜单承载收益算法与恢复历史。终端顶栏、指数栏和状态栏固定，只有主区滚动；收益读数不完整的日期在图表中留空。终端跟随应用的亮色与暗色主题，在白色和黑色行情皮肤之间切换；两种主题都保持红涨绿跌的约定，色值按底色分别校准。显示模式保存在当前实例 `config/gui.yml` 的 `base_report_mode`，完整行为见[基建报表页面](../docs/subsystems/web-access.md#base-report-page)。

[森空岛签到统计](src/pages/SklandStats.vue)按当月签到次数排列奖励。在顶部切换月份，在明细区选择账号和渠道，可点击奖励格查看奖励，也可按实际日期查看失败记录和本机奖励统计。点击「刷新签到统计」可重新读取当月进度。统计口径和接口见[森空岛签到统计页面](../docs/subsystems/web-access.md#skland-check-in-statistics-page)。

[目录定义](src/configuration/catalog.js)统一规定两页的分组、条目、稳定标识、地址、搜索关键词和旧链接解析；[任务状态](src/configuration/taskState.js)负责开关含义、状态标签、执行节奏、每行摘要和前提条件。任务配置页右侧的[任务导航](src/configuration/TaskNavigation.vue)按执行节奏列出全部任务，每行显示任务名和一行摘要，可启停的任务还显示开关。内容区按导航顺序连续显示任务，标题旁的状态标签也能切换同一项任务。搜索框列出匹配的任务，以及设置中匹配的分类和分组。[任务内容](src/configuration/TaskPanel.vue)统一绘制任务的说明、执行节奏、前提条件和相关页面，[各项任务的编辑器](src/configuration/tasks/)用[参数行](src/configuration/kit/TaskFields.vue)只列出这项任务自己的参数，排版与设置行相同，第一次打开时才加载，之后保持挂载。设置页头的搜索框按分类和分组列出结果，并标出所在位置，点击后直接打开并定位到那一组。设置的每一行都用[设置组件](src/configuration/kit/)绘制：左侧说明这一项做什么或当前选择的结果，右侧放控件，开关类设置统一使用开关。已打开过的编辑器保持挂载，在条目之间、两页之间切换或搜索时不会丢失草稿。旧的 `idle`、`window`、`assistant`、`income`、`mower-profiles` 等标识打开它们现在所在的分类和分组，`credit`、`daily` 分别打开“访问好友”和“森空岛签到”。表单保存与设备草稿沿用原有规则。

进入任务配置或设置不会改变主侧栏的展开、收起或隐藏状态。移动端底栏提供“任务”“排班”“养成”“日志”“报表”“基建技能”“更多”，“任务”直接打开任务配置，并在各项任务的地址上保持高亮。“排班”仍提供正常、救急排班入口；主侧栏保留“排班编辑”，不显示“救急排班编辑”。自动救急的详情提供“打开救急排班”入口。

旧地址 `/task-settings` 和 `/maasettings` 打开任务配置，`/mowersettings` 打开设置，旧的设置锚点和侧栏快捷入口打开对应的任务或分类。直接独立启动的实例保留完整连接设置；由多开管理器启动的实例在对应分类中说明由管理器设置。页面、地址、保存和旧链接的完整规则见[任务配置与设置规则](../docs/subsystems/web-access.md#configuration-pages)。

## 开发

先按[根目录部署说明](../README.md#源码部署)准备 Python、Node.js、依赖和前端初始构建。以下以 Windows PowerShell 为例；其他系统使用根目录说明中的虚拟环境解释器。

### 使用示例数据预览

多开管理器可运行 `npm run preview:manager`，打开 `http://127.0.0.1:5188/manager/preview.html`。此入口只在本地开发的 `manager-preview` 模式启用，使用内存中的示例实例与连接测试结果，不读取用户配置、不连接设备。可检查实例搜索、筛选、选择和启停，以及设备检测、选择、测试和保存流程；未实现的操作会提示不在预览范围内。

在 `ui/` 下运行：

```powershell
npm run preview:mock
```

打开 [离线预览](http://127.0.0.1:5179/?window_shell=1)，可查看带有 64 行日志、五项任务和示例截图的界面。养成规划页面另带 26 位干员的练度、计划、材料与公开样本示例数据，可在预览中切换总览、干员、材料与统计视图。预览使用真实页面组件，数据和设置编辑仅保存在浏览器内存中，刷新后恢复示例；截图标注为“离线预览 · 示例截图”。预览模式拦截接口和 WebSocket 请求，未提供的操作会返回拒绝结果。预览地址追加 `watermark=0` 可关闭示例水印，仅影响当前预览会话；该参数不改变真实页面的水印设置。追加 `latency=800` 时，每个示例接口和示例日志连接都晚 800 毫秒响应（最多 10 秒），用来查看启动画面和加载过程；同时追加 `window_theme=dark` 时，启动画面从第一帧起就按深色主题绘制，与桌面窗口一致。追加 `mower_version=4.1.6` 等版本号时，侧栏按这个版本号显示，可用来查看正式版、公测版和开发版各自的版本号颜色。追加 `run=idle` 时，示例实例处于已停止状态，没有日志、截图、任务列表和今日任务记录，运行日志页显示未开始时排在底部中央的操作按钮。

[本地启动配置](../.claude/launch.json)的 `ui` 使用此浏览器预览入口；`ui-real` 保留真实后端联调入口。

要在 pywebview 桌面壳中查看同一套示例数据，先在 `ui/` 下构建示例页面，再回到仓库根目录启动：

```powershell
npm run build:mock
cd ..
python webview_ui.py --preview
```

示例构建写入独立的 `ui/dist-preview/`，桌面预览只为该目录启动本地静态服务，使用真实窗口按钮、拖动、缩放和系统边框。窗口关闭后释放静态服务，示例配置编辑保留在内存中。原有 `npm run build` 和 `python webview_ui.py` 继续使用真实数据；缺少示例构建时，`--preview` 会提示先运行 `npm run build:mock`。预览入口及其验证边界见[Web 访问与桌面实例说明](../docs/subsystems/web-access.md#8-offline-desktop-preview)。

### 后端

在仓库根目录启动后端和桌面窗口，并允许指定的 Vite 回环端口：

```powershell
$env:MOWER_DEV_PORT = '5173'
.\.venv\Scripts\python.exe webview_ui.py
```

在托盘菜单中选择「在浏览器中打开网页面板」。该地址包含后端实际端口及当前会话的 `token`。后端端口和 Vite 端口是两个不同的端口。

### 前端

在 `ui/` 下创建 `.env.development.local`，将 `VITE_HTTP_URL` 设为刚才地址的来源部分，不含查询参数。例如实际后端地址为 `http://127.0.0.1:18080/?token=…` 时：

```dotenv
VITE_HTTP_URL="http://127.0.0.1:18080"
```

在另一个 PowerShell 终端进入 `ui/`，使用与后端相同的 Vite 端口：

```powershell
$env:MOWER_DEV_PORT = '5173'
npm ci
npm run dev
```

在 Vite 输出的地址后追加后端地址中的 `?token=…`，保留原值。HTTP 请求及 WebSocket 都需要该凭证；只更改 `VITE_HTTP_URL` 无法通过认证。后端重启后，重新核对实际端口和会话凭证；更改 `.env.development.local` 后重启 Vite。

端口占用时，Vite 会报错。更换 Vite 端口需在后端和前端终端设置相同的 `MOWER_DEV_PORT` 并重启它们。认证与来源限制见[开发来源诊断](../docs/cookbook/device-troubleshooting.md#local-development-origin)。

## 修改入口与定向验证

| 任务                                       | 源码入口                                                                                                                                                                                                                                                                                                                                                                              | 离线验证入口                                                                                                                                                                                                                                                                                                                                                                                                                                                                                |
| :----------------------------------------- | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | :------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 设备选择、检测与设置保存                   | [DeviceSettings.vue](src/components/DeviceSettings.vue)、[deviceSettings.js](src/utils/deviceSettings.js)                                                                                                                                                                                                                                                                             | [deviceSettings.test.js](src/utils/deviceSettings.test.js)、[DeviceSettings.test.js](src/components/DeviceSettings.test.js)                                                                                                                                                                                                                                                                                                                                                                 |
| 配置差量保存                               | [config.js](src/stores/config.js)                                                                                                                                                                                                                                                                                                                                                     | [configPartial.test.js](src/stores/configPartial.test.js)                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| 导航与固定品牌头                           | [App.vue](src/App.vue)、[SidebarBrand.vue](src/components/SidebarBrand.vue)、[AppSidebar.vue](src/components/AppSidebar.vue)、[navigation.js](src/navigation.js)                                                                                                                                                                                                                      | [App.test.js](src/App.test.js)、[NavigationShell.test.js](src/components/NavigationShell.test.js)、[navigation.test.js](src/navigation.test.js)                                                                                                                                                                                                                                                                                                                                             |
| 移动端底栏与页面选择                       | [MobileTabBar.vue](src/components/MobileTabBar.vue)、[navigation.js](src/navigation.js)                                                                                                                                                                                                                                                                                               | [MobileTabBar.test.js](src/components/MobileTabBar.test.js)、[navigation.test.js](src/navigation.test.js)                                                                                                                                                                                                                                                                                                                                                                                   |
| 任务与设置搜索                             | [catalog.js](src/configuration/catalog.js)、[settingsSearch.js](src/utils/settingsSearch.js)、[TaskConfig.vue](src/pages/TaskConfig.vue)、[SettingsSearchResults.vue](src/configuration/SettingsSearchResults.vue)                                                                                                                                                                    | [catalog.test.js](src/configuration/catalog.test.js)、[configurationPages.test.js](src/pages/configurationPages.test.js)                                                                                                                                                                                                                                                                                                                                                                    |
| 侧栏弹窗、分组、顺序与显示偏好             | [AppSidebar.vue](src/components/AppSidebar.vue)、[SidebarEditor.vue](src/components/SidebarEditor.vue)、[SidebarCustomize.vue](src/components/SidebarCustomize.vue)、[sidebarPreferences.js](src/composables/sidebarPreferences.js)                                                                                                                                                   | [SidebarEditor.test.js](src/components/SidebarEditor.test.js)、[SidebarCustomize.test.js](src/components/SidebarCustomize.test.js)、[sidebarPreferences.test.js](src/composables/sidebarPreferences.test.js)、[AppSidebar.test.js](src/components/AppSidebar.test.js)、[NavigationShell.test.js](src/components/NavigationShell.test.js)                                                                                                                                                    |
| 侧栏滚动、上下三角与端点状态               | [SidebarScroll.vue](src/components/SidebarScroll.vue)                                                                                                                                                                                                                                                                                                                                 | [SidebarScroll.test.js](src/components/SidebarScroll.test.js)                                                                                                                                                                                                                                                                                                                                                                                                                               |
| 当前实例侧栏保存与窗口偏好并发写入         | [gui.py](../arknights_mower/utils/config/gui.py)、[侧栏 API](../arknights_mower/views/gui.py)                                                                                                                                                                                                                                                                                         | [gui_sidebar_tests.py](../arknights_mower/tests/gui_sidebar_tests.py)、[webview_ui_tests.py](../arknights_mower/tests/webview_ui_tests.py)                                                                                                                                                                                                                                                                                                                                                  |
| 拖动浮层、卡片预览与缩放定位               | [drag.css](src/styles/drag.css)、[dragPreview.js](src/utils/dragPreview.js)、[sortablePreview.js](src/utils/sortablePreview.js)                                                                                                                                                                                                                                                       | [dragPreview.test.js](src/utils/dragPreview.test.js)、[sortablePreview.test.js](src/utils/sortablePreview.test.js)                                                                                                                                                                                                                                                                                                                                                                          |
| 本机多开管理器、桌面桥接与普通网页请求拒绝 | [MowerManager.vue](manager/MowerManager.vue)、[实例 HTTP 拒绝入口](../arknights_mower/views/instances.py)                                                                                                                                                                                                                                                                             | [MowerManager.test.js](manager/MowerManager.test.js)、[instances_http_tests.py](../arknights_mower/tests/instances_http_tests.py)                                                                                                                                                                                                                                                                                                                                                           |
| 标题栏、Mower 下拉菜单与身份信息           | [App.vue](src/App.vue)、[WindowTitlebar.vue](src/components/WindowTitlebar.vue)、[AppMenuBar.vue](src/components/AppMenuBar.vue)                                                                                                                                                                                                                                                      | [App.test.js](src/App.test.js)、[WindowTitlebar.test.js](src/components/WindowTitlebar.test.js)、[AppMenuBar.test.js](src/components/AppMenuBar.test.js)                                                                                                                                                                                                                                                                                                                                    |
| 任务配置、设置与主页任务列表               | [TaskConfig.vue](src/pages/TaskConfig.vue)、[Settings.vue](src/pages/Settings.vue)、[TaskNavigation](src/configuration/TaskNavigation.vue)、[TaskPanel.vue](src/configuration/TaskPanel.vue)、[任务编辑器](src/configuration/tasks/)、[taskState.js](src/configuration/taskState.js)、[dailyStatus.js](src/configuration/dailyStatus.js)、[设置分类](src/configuration/sections/)、[Log.vue](src/pages/Log.vue) | [configurationPages.test.js](src/pages/configurationPages.test.js)、[taskState.test.js](src/configuration/taskState.test.js)、[tasks.test.js](src/configuration/tasks/tasks.test.js)、[dailyStatus.test.js](src/configuration/dailyStatus.test.js)、[sections.test.js](src/configuration/sections/sections.test.js)、[networkAdaptive.test.js](src/configuration/networkAdaptive.test.js)、[routes.test.js](src/routes.test.js)、[Log.test.js](src/pages/Log.test.js)、[App.test.js](src/App.test.js)、[navigation.test.js](src/navigation.test.js) |
| 设置分类导航与设置行                       | [Settings.vue](src/pages/Settings.vue)、[SettingsNavigation.vue](src/configuration/SettingsNavigation.vue)、[settingsOverview.js](src/configuration/settingsOverview.js)、[SettingsCategory.vue](src/configuration/SettingsCategory.vue)、[设置组件](src/configuration/kit/)、[settings.css](src/styles/settings.css)                                                                 | [configurationPages.test.js](src/pages/configurationPages.test.js)、[settingsOverview.test.js](src/configuration/settingsOverview.test.js)、[catalog.test.js](src/configuration/catalog.test.js)、[sections.test.js](src/configuration/sections/sections.test.js)、[App.test.js](src/App.test.js)                                                                                                                                                                                           |
| 软件版本显示、类型语言与资源版本徽标       | [SoftwareVersionPreference.vue](src/components/SoftwareVersionPreference.vue)、[SoftwareVersionBadge.vue](src/components/SoftwareVersionBadge.vue)、[SidebarBrand.vue](src/components/SidebarBrand.vue)、[versionBadges.js](src/utils/versionBadges.js)                                                                                                                               | [SoftwareVersionPreference.test.js](src/components/SoftwareVersionPreference.test.js)、[SidebarBrand.test.js](src/components/SidebarBrand.test.js)、[versionBadges.test.js](src/utils/versionBadges.test.js)、[gui.test.js](src/stores/gui.test.js)、[gui_appearance_tests.py](../arknights_mower/tests/gui_appearance_tests.py)                                                                                                                                                            |
| 基建报表、订单分布与股票模式               | [report.vue](src/pages/report.vue)、[StockReport.vue](src/components/report/StockReport.vue)、[BaseReportHelp.vue](src/components/report/BaseReportHelp.vue)、[baseReport.js](src/utils/baseReport.js)、[reportMarket.js](src/utils/reportMarket.js)、[gui.js](src/stores/gui.js)、[外观 API](../arknights_mower/views/gui.py)                                                        | [report.test.js](src/pages/report.test.js)、[StockReport.test.js](src/components/report/StockReport.test.js)、[baseReport.test.js](src/utils/baseReport.test.js)、[reportMarket.test.js](src/utils/reportMarket.test.js)、[gui.test.js](src/stores/gui.test.js)、[gui_appearance_tests.py](../arknights_mower/tests/gui_appearance_tests.py)                                                                                                                                                |
| 森空岛签到统计                             | [SklandStats.vue](src/pages/SklandStats.vue)、[skland/](src/skland/)、[skland.py](../arknights_mower/views/skland.py)、[skland_statistics.py](../arknights_mower/utils/skland_statistics.py)                                                                                                                                                                                          | [SklandStats.test.js](src/pages/SklandStats.test.js)、[skland/statistics.test.js](src/skland/statistics.test.js)、[skland_statistics_tests.py](../arknights_mower/tests/skland_statistics_tests.py)                                                                                                                                                                                                                                                                                         |
| 排班验证                                   | [plan.js](src/stores/plan.js)                                                                                                                                                                                                                                                                                                                                                         | [planValidation.test.js](src/stores/planValidation.test.js)                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| 养成规划工作区                             | [MasteryRecommendation.vue](src/pages/MasteryRecommendation.vue)、[growth/](src/growth/)、[GrowthCraftingOrder.vue](src/components/GrowthCraftingOrder.vue)、[growth-planning.md](../docs/subsystems/growth-planning.md#workspace-views)                                                                                                                                              | [MasteryRecommendation.test.js](src/pages/MasteryRecommendation.test.js)、[growthFormatters.test.js](src/growth/growthFormatters.test.js)、[growthRecommendation.test.js](src/growth/growthRecommendation.test.js)、[GrowthOperatorCard.test.js](src/growth/GrowthOperatorCard.test.js)、[GrowthCraftingOrder.test.js](src/components/GrowthCraftingOrder.test.js)、[preview/mock.test.js](preview/mock.test.js)                                                                            |

从 `ui/` 执行与改动有关的测试，例如：

```bash
npm test -- src/utils/deviceSettings.test.js src/components/DeviceSettings.test.js
```

这些测试使用离线输入与替代的请求或组件依赖，验证界面状态和请求行为；通过不代表后端或真实设备完成操作。跨越配置、设备或调度边界时，沿[设备规范](../docs/subsystems/device-control.md#start-with-the-affected-operation)或[调度规范](../docs/subsystems/base-scheduler.md#start-with-the-affected-operation)选择对应后端测试。[UI 规范](AGENTS.md)规定配置与状态边界。

## 代码检查

在 `ui/` 中执行只读检查：

```bash
npm run lint:check
```

[ESLint 配置](eslint.config.js)检查 `.vue`、`.js`、`.jsx`、`.cjs` 和 `.mjs` 文件，使用 JavaScript recommended 与 Vue essential 规则。配置继续读取 [.gitignore](.gitignore) 中的忽略规则，并忽略隐藏文件和目录；浏览器源码与 Node 构建脚本分别使用对应的全局变量。

ESLint 使用 TypeScript 解析器检查 Vue 文件中的 TypeScript 脚本，并检查未使用的变量。独立 `.ts` 文件不在 ESLint 配置的检查范围内。

需要自动修复时执行 `npm run lint`，完成后审阅文件差异并运行受影响组件或工具的定向测试。格式检查和整理继续使用 Prettier。

## 构建与打包

需要生产静态文件时，在 `ui/` 执行：

```bash
npm run build
```

构建产物供后端与桌面启动器使用。平台打包与发布检查由[本地打包说明](../docs/cookbook/packaging.md)维护。
