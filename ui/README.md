# Mower Web UI

Mower 的 Vue 3 前端运行在桌面 WebView 和浏览器中。可以先[用示例数据预览](#使用示例数据预览)，再按[修改入口与定向验证](#修改入口与定向验证)查找组件和测试。联调时由 Vite 提供前端，连接本仓库的 Python 后端。

## 设计一个页面

先确定用户打开页面后需要判断什么、最常做什么。以报表为例，用户要知道正在看哪个账号、哪段时间的数据。把范围和结果放在一起，刷新放在页头，单条记录的操作放在该记录旁边。加载失败时要能区分“没有记录”和“未能读取”。

[设计原则与验收方法](../.agents/skills/mower-ui/SKILL.md)说明如何安排信息和操作。按要解决的问题选择参考。

| 设计问题 | 参考与实例 |
| --- | --- |
| 怎样安排标题、筛选和详情 | [页面布局与控件](../.agents/skills/mower-ui/references/layout-and-controls.md) · [森空岛签到统计](src/pages/SklandStats.vue) |
| 什么时候需要铺满工作区 | [工作区布局](../.agents/skills/mower-ui/references/layout-and-controls.md#workspaces) · [基建报表的两种模式](src/pages/report.vue) |
| 什么时候用开关、下拉框、单选项或预览卡 | [设置与任务控件选择](../.agents/skills/mower-ui/references/configuration-pages.md#settings-controls-and-task-fields) · [设置组件](src/configuration/kit/) |
| 怎样表达状态、区分浮层、处理加载和失败 | [颜色、层次与反馈](../.agents/skills/mower-ui/references/surfaces-and-motion.md) · [主题](src/theme/mower.js) |
| 新入口放在哪里，怎样在手机上找到它 | [导航与窗口](../.agents/skills/mower-ui/references/navigation-shell.md) · [导航定义](src/navigation.js) |

<a id="任务配置与设置"></a>

## 查找现有行为

[Arknights Mower Web 访问子系统说明](../docs/subsystems/web-access.md#6-frontend-navigation)维护页面行为。[前端开发规则](AGENTS.md)规定配置保存与设备选择的边界。

- **任务配置与设置**　[地址与旧链接](../docs/subsystems/web-access.md#configuration-pages)、[连续滚动与分栏](../docs/subsystems/web-access.md#configuration-navigation)、[任务参数](../docs/subsystems/web-access.md#task-parameters)、[设置分类](../docs/subsystems/web-access.md#settings-page)、[搜索](../docs/subsystems/web-access.md#settings-search)。
- **侧栏与窗口**　[布局与编辑](../docs/subsystems/web-access.md#sidebar-layout-and-editing)、[移动端底栏](../docs/subsystems/web-access.md#mobile-navigation)、[保存偏好](../docs/subsystems/web-access.md#sidebar-preferences)、[共用菜单](../docs/subsystems/web-access.md#shared-app-menus)、[版本徽标](../docs/subsystems/web-access.md#sidebar-version-badges)、[版本水印](../docs/subsystems/web-access.md#version-watermark)、[桌面窗口](../docs/subsystems/desktop-window.md)。
- **实例与档案**　[多开管理器](../docs/subsystems/web-access.md#7-desktop-instance-manager)、[受管理实例设置](../docs/subsystems/web-access.md#managed-device-configuration)、[连接与检测](../docs/subsystems/device-control.md#start-with-the-affected-operation)、[档案切换与导入](../docs/subsystems/config-profiles.md#frontend-boundary)。
- **运行日志与报表**　[日志布局](../docs/subsystems/web-access.md#running-log-layout)、[日志内容](../docs/subsystems/web-access.md#running-log-presentation)、[基建报表](../docs/subsystems/web-access.md#base-report-page)、[森空岛签到统计](../docs/subsystems/web-access.md#skland-check-in-statistics-page)。

## 开发

先按[根目录部署说明](../README.md#源码部署)准备 Python、Node.js、依赖和前端初始构建。以下以 Windows PowerShell 为例；其他系统使用根目录说明中的虚拟环境解释器。

### 构建收益演算模块

正式发布和 Docker 镜像随 WebUI 提供收益演算加速模块。源码构建可用 rustup 安装稳定版 Rust，[工具链配置](../native/riic/rust-toolchain.toml)会为演算模块准备 `wasm32-unknown-unknown` 目标。在 `ui/` 运行 `npm run build` 时，Vite 使用 [Cargo 锁文件](../native/riic/Cargo.lock)编译模块。开发服务器默认使用旧版模拟。设置环境变量 `MOWER_RIIC_ENGINE=wasm` 可在开发或构建时强制编译，编译失败会中止。未设置时，本地构建遇到编译失败会提示并保留旧版模拟。GitHub Actions 的生产构建默认要求编译成功，供中转发布流程预先计算加速版的构建标识。显式设置 `MOWER_RIIC_ENGINE=ts` 可跳过编译。

只包含旧版模拟的构建可以直接在本地使用。官方中转默认发布加速版资源，旧版构建有独立标识，只有另行发布对应的资源清单后才能通过中转打开。使用正式版时，勾选「使用旧版模拟」即可切换演算方式，无需重新构建。

从仓库根目录运行 `cargo test --locked --lib --manifest-path native/riic/Cargo.toml` 检查调度和生产。完成带加速模块的生产构建后，从 `ui/` 运行 `node scripts/checkIncomeWasm.mjs`，用同一份完整排班对照两个 Worker 的理论收益和固定种子抽单。演算和回退规则见[排班编辑器说明](../docs/subsystems/plan-editor.md#income-export)。

### 使用示例数据预览

多开管理器可运行 `npm run preview:manager`，打开 `http://127.0.0.1:5188/manager/preview.html`。此入口只在本地开发的 `manager-preview` 模式启用，使用内存中的示例实例与连接测试结果，不读取用户配置、不连接设备。可检查实例搜索、筛选、选择和启停，以及设备检测、选择、测试和保存流程；未实现的操作会提示不在预览范围内。

在 `ui/` 下运行：

```powershell
npm run preview:mock
```

打开[离线预览](http://127.0.0.1:5179/?window_shell=1)，可以看到 64 行日志、五项任务和标有“离线预览 · 示例截图”的截图。预览使用实际页面组件，在浏览器内存中保存示例数据和设置编辑，刷新后恢复。预览会拦截接口和 WebSocket 请求，未提供的操作会返回拒绝结果。

养成规划页面提供 26 位干员的练度、计划、材料和公开样本，可切换总览、干员、材料和统计视图。公招统计页面提供四个公招位的状态、人力办公室与中枢和宿舍的轮换安排、历史统计、公招位使用情况和稀有标签手动选择示例，可切换总览、招募结果、标签统计、公招计算和记录视图。

| 预览参数 | 可以检查的效果 |
| --- | --- |
| `manual=0` | 关闭公招待处理示例。 |
| `empty=1` | 查看公招统计没有数据时的页面。 |
| `watermark=0` | 在本次预览中隐藏示例水印，实际设置保持不变。 |
| `latency=800` | 示例接口和日志连接延迟 800 毫秒响应，最多 10 秒。加上 `window_theme=dark` 可从启动第一帧检查深色窗口。 |
| `mower_version=4.1.6` | 按给定版本号显示侧栏徽标，可比较正式版、公测版和开发版的颜色。 |
| `run=idle` | 查看已停止的实例。日志、截图、任务列表和今日任务记录为空，操作按钮位于日志页底部中央。 |

[本地启动配置](../.claude/launch.json)的 `ui` 使用浏览器预览，`ui-real` 连接实际后端。

#### 对照页面布局

启动离线预览后，按[页面验收方法](../.agents/skills/mower-ui/SKILL.md#review-the-result)检查改动。本节链接统一使用 `window_shell=0` 隐藏模拟窗口外壳，便于在相同的视口下比较页面。

- [森空岛签到统计](http://127.0.0.1:5179/record/skland?window_shell=0)与[基建报表](http://127.0.0.1:5179/record/report?window_shell=0)分别展示单个操作和多项操作。把视口从 641px 缩到 640px，再缩到手机宽度，检查标题、筛选项和刷新按钮能否全部看清并操作。
- 打开[回收站材料统计](http://127.0.0.1:5179/record/recycling?window_shell=0)，缩小日期范围，核对收取明细、材料数量和品质图。[上传失败的示例](http://127.0.0.1:5179/record/recycling?window_shell=0&recycling=retry)中只有一条失败记录。点击“重试上传”，确认该记录从“待上传”变为“已上传”，汇总数量保持不变。比较[没有记录](http://127.0.0.1:5179/record/recycling?window_shell=0&recycling=empty)和[读取失败](http://127.0.0.1:5179/record/recycling?window_shell=0&recycling=error)，检查读取失败时是否仍能刷新。
  - 验证多条记录时，在 `ui/` 下运行 `npm test -- src/pages/RecyclingStats.test.js`。[定向测试](src/pages/RecyclingStats.test.js)模拟两条记录先后重试失败，检查翻页返回后错误是否仍对应原记录，以及重试成功后是否只清除该条错误。
- 打开[养成规划](http://127.0.0.1:5179/mastery-recommendation?window_shell=0)，查看训练队列和材料准备情况。在[干员](http://127.0.0.1:5179/mastery-recommendation?window_shell=0&view=operators)中切换技能或模组，核对卡片上的[游戏图标](src/assets/growth/README.md)、名称和等级。点击卡片打开干员档案。
- 将基建报表切换到[暗色股票模式](http://127.0.0.1:5179/record/report?window_shell=0&base_report_mode=stock&theme=dark)。检查标准页头是否收起，缩短窗口后能否滚动主区并切回标准模式。
- 在[运行](http://127.0.0.1:5179/settings/run?window_shell=0)搜索“任务结束后”，用键盘选择“关闭模拟器”。检查新增的 MuMu 12 选项和原有控件的位置，切回“不做处理”后再核对分组边界。
- 打开[延迟加载的设置](http://127.0.0.1:5179/settings/interface?window_shell=0&latency=800)，先观察加载过程，再用浏览器开发者工具查看[分组](src/styles/settings.css)的实际宽度。分组从 561px 缩到 560px 时，主题选项移到说明下方，单独的开关仍在右侧。用 Tab 进入主题选项，用方向键切换，再按 Tab 离开。切换[右侧导航与顶部选择器](../docs/subsystems/web-access.md#configuration-navigation)则取决于整个内容区的宽度。
- 打开[未启动的运行日志](http://127.0.0.1:5179/?window_shell=0&run=idle)，检查没有日志、任务和截图时能否直接找到“开始执行”按钮。
- 在同一预览中进入“设置 → 界面 → [节日装饰](../docs/subsystems/web-access.md#holiday-decorations)”，切换“圣诞节装饰”。检查 Mower 标志上的圣诞帽和标题栏的灯串，确认侧栏和手机导航抽屉底部保持原样。切换前后侧栏版本号、运行日志背景和操作按钮保持不变。

#### 桌面窗口预览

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

| 共享界面 | 源码入口 | 离线验证入口 |
| --- | --- | --- |
| 页面宽度、页头和操作区 | [PageLayout](src/components/PageLayout.vue)、[PageHeader](src/components/PageHeader.vue)、[字号与间距](src/styles/breakpoints.css) | [PageLayout.test.js](src/components/PageLayout.test.js)、[页面布局对照](#对照页面布局) |
| 视图切换与读数 | [WorkspaceViewNav](src/components/WorkspaceViewNav.vue)、[MetricSummary](src/components/MetricSummary.vue) | [WorkspaceViewNav.test.js](src/components/WorkspaceViewNav.test.js)、[MetricSummary.test.js](src/components/MetricSummary.test.js) |
| 明暗主题、圆角与浮层 | [mower.js](src/theme/mower.js)、[mower.css](src/theme/mower.css) | [mower.test.js](src/theme/mower.test.js)、[App.test.js](src/App.test.js) |
| 版本水印 | [VersionWatermarkPreference.vue](src/components/VersionWatermarkPreference.vue) | [VersionWatermarkPreference.test.js](src/components/VersionWatermarkPreference.test.js) |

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
| 下拉选择与外观预览                         | [InlineChoice.vue](src/components/InlineChoice.vue)、[SettingsPreviewChoice.vue](src/components/SettingsPreviewChoice.vue)、[choiceFocus.js](src/composables/choiceFocus.js)                                                                                                                                                                                                          | [InlineChoice.test.js](src/components/InlineChoice.test.js)、[SettingsPreviewChoice.test.js](src/components/SettingsPreviewChoice.test.js)、[choiceFocus.test.js](src/composables/choiceFocus.test.js)                                                                                                                                                                                                                                                                                      |
| 软件版本显示、类型语言与资源版本徽标       | [SoftwareVersionPreference.vue](src/components/SoftwareVersionPreference.vue)、[SoftwareVersionBadge.vue](src/components/SoftwareVersionBadge.vue)、[SidebarBrand.vue](src/components/SidebarBrand.vue)、[versionBadges.js](src/utils/versionBadges.js)                                                                                                                               | [SoftwareVersionPreference.test.js](src/components/SoftwareVersionPreference.test.js)、[SidebarBrand.test.js](src/components/SidebarBrand.test.js)、[versionBadges.test.js](src/utils/versionBadges.test.js)、[gui.test.js](src/stores/gui.test.js)、[gui_appearance_tests.py](../arknights_mower/tests/gui_appearance_tests.py)                                                                                                                                                            |
| 基建报表、订单分布与股票模式               | [report.vue](src/pages/report.vue)、[StockReport.vue](src/components/report/StockReport.vue)、[BaseReportHelp.vue](src/components/report/BaseReportHelp.vue)、[baseReport.js](src/utils/baseReport.js)、[reportMarket.js](src/utils/reportMarket.js)、[gui.js](src/stores/gui.js)、[外观 API](../arknights_mower/views/gui.py)                                                        | [report.test.js](src/pages/report.test.js)、[StockReport.test.js](src/components/report/StockReport.test.js)、[baseReport.test.js](src/utils/baseReport.test.js)、[reportMarket.test.js](src/utils/reportMarket.test.js)、[gui.test.js](src/stores/gui.test.js)、[gui_appearance_tests.py](../arknights_mower/tests/gui_appearance_tests.py)                                                                                                                                                |
| 回收站材料统计 | [RecyclingStats.vue](src/pages/RecyclingStats.vue)、[回收站收取与上报](../docs/subsystems/base-scheduler.md#recycling-drop-reporting)、[预览数据](preview/recycling.js) | [RecyclingStats.test.js](src/pages/RecyclingStats.test.js)、[preview/mock.test.js](preview/mock.test.js) |
| 森空岛签到统计                             | [SklandStats.vue](src/pages/SklandStats.vue)、[skland/](src/skland/)、[skland.py](../arknights_mower/views/skland.py)、[skland_statistics.py](../arknights_mower/utils/skland_statistics.py)                                                                                                                                                                                          | [SklandStats.test.js](src/pages/SklandStats.test.js)、[skland/statistics.test.js](src/skland/statistics.test.js)、[skland_statistics_tests.py](../arknights_mower/tests/skland_statistics_tests.py)                                                                                                                                                                                                                                                                                         |
| 排班验证                                   | [plan.js](src/stores/plan.js)                                                                                                                                                                                                                                                                                                                                                         | [planValidation.test.js](src/stores/planValidation.test.js)                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| 养成规划工作区 | [MasteryRecommendation.vue](src/pages/MasteryRecommendation.vue)、[growth/](src/growth/)、[GrowthCraftingOrder.vue](src/components/GrowthCraftingOrder.vue)、[growth-planning.md](../docs/subsystems/growth-planning.md#workspace-views) | [MasteryRecommendation.test.js](src/pages/MasteryRecommendation.test.js)、[growthFormatters.test.js](src/growth/growthFormatters.test.js)、[growthRecommendation.test.js](src/growth/growthRecommendation.test.js)、[GrowthOperatorCard.test.js](src/growth/GrowthOperatorCard.test.js)、[GrowthCraftingOrder.test.js](src/components/GrowthCraftingOrder.test.js)、[preview/mock.test.js](preview/mock.test.js) |
| 仓库 | [depot.vue](src/pages/depot.vue)、[DepotBaselinePicker.vue](src/components/DepotBaselinePicker.vue)、[depot_inventory.js](src/utils/depot_inventory.js) | [depot.test.js](src/pages/depot.test.js)、[depot_inventory.test.js](src/utils/depot_inventory.test.js) |
| 公招统计与手动选择 | [RecruitmentStats.vue](src/pages/RecruitmentStats.vue)、[recruitment/](src/recruitment/)、[recruitment.md](../docs/subsystems/recruitment.md#manual-tag-selection) | [RecruitmentStats.test.js](src/pages/RecruitmentStats.test.js)、[RecruitOverview.test.js](src/recruitment/RecruitOverview.test.js)、[RecruitSlotBoard.test.js](src/recruitment/RecruitSlotBoard.test.js)、[RecruitBaseStaffing.test.js](src/recruitment/RecruitBaseStaffing.test.js)、[RecruitManualPanel.test.js](src/recruitment/RecruitManualPanel.test.js)、[RecruitCalculator.test.js](src/recruitment/RecruitCalculator.test.js)、[calculator.test.js](src/recruitment/calculator.test.js)、[baseStaffing.test.js](src/recruitment/baseStaffing.test.js)、[events.test.js](src/recruitment/events.test.js)、[preview/recruitment.test.js](preview/recruitment.test.js) |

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

[Oxlint](.oxlintrc.json) 检查独立的 JavaScript 和 TypeScript 文件。[ESLint](eslint.config.js) 检查 Vue 模板和组件脚本，保留 Vue essential 规则、TypeScript 解析器和未使用变量检查。两者共用图标导入规则，图标路径使用 `@vicons/<pkg>/es/<Icon>`。

执行 `npm run lint` 可自动修复部分问题。[Oxfmt](.oxfmtrc.json) 负责格式化，在 `ui/` 运行 `npm run format:check` 检查格式，运行 `npm run format` 整理代码。两条格式化命令和 Oxlint 都跳过按来源摘要维护的 `src/riic/vendor/`。修改后审阅差异并运行受影响组件或工具的定向测试。

## 构建与打包

需要生产静态文件时，在 `ui/` 执行：

```bash
npm run build
```

构建产物供后端与桌面启动器使用。平台打包与发布检查由[本地打包说明](../docs/cookbook/packaging.md)维护。
