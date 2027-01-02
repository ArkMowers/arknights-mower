`.github/workflows/release-build.yml` 是正式版与 alpha 测试版共用的跨平台
构建和 GitHub Release 流程。它使用 PyInstaller 6.22.2 构建 Windows x64、
Linux x64、Linux ARM64 与 macOS ARM64 产物，另生成供现有 Android 宿主使用的 Mower 程序热更新包。

## 发布入口

### 发布准备

`.github/workflows/prepare-release.yml` 提供 `workflow_dispatch` 手动入口。
[GitHub 的手动运行说明](https://docs.github.com/actions/how-tos/manage-workflow-runs/manually-run-a-workflow)
要求 workflow 已经存在于默认分支。维护者可以在运行时选择包含发布文件的目标
分支，再输入版本号。

如果默认分支没有 `prepare-release.yml`，请按[外部 tag](#外部-tag)流程发布。

发布准备任务按照以下顺序处理目标分支：

1. 确认运行目标是分支，并验证版本格式。
2. 检查 `origin` 是否指向当前 GitHub 仓库、远端分支是否发生变化，以及目标
   tag 是否已经存在。
3. 使用 `scripts/inject_version.py` 更新版本文件，使用
   `scripts/changelog_generator.py` 更新 `CHANGELOG.md`。
4. 创建发布准备提交和 annotated tag，再通过一次 `git push --atomic` 将两者
   写入所选分支和当前仓库。提交或 tag 任意一项无法写入时，远端不会保留另一项。
5. 将 tag 名称和提交 SHA 传给 `release-build.yml`，在同一次 workflow 链路中
   继续构建和发布。

默认分支包含 `prepare-release.yml` 时，维护者可在 Release PR 合入目标分支后，从 GitHub Actions
选择该分支并运行发布准备任务。

`release-build.yml` 在完整包全部上传到主仓 Release 后，请求 MowerRelease 镜像完整包并生成 OTA。
每个版本无须另开 OTA 发布 PR。OTA 仅为 Windows x64 和 Android ARM64 生成，包含 Nightly。
Linux 与 macOS ARM64 使用完整包。即时跨仓库触发需要主仓配置仅授权 MowerRelease
Contents 写入的 `MOWER_RELEASE_TOKEN`；未配置时，MowerRelease 每五分钟
自动检查最新 Release 并补发 OTA。正式版没有完整安装包时会跳过镜像。

主仓随后向 `ALEXsun0/arknights-mower-android` 发送带本次发布标签的 `mower-release`
通知。主仓的 `ANDROID_RELEASE_TOKEN` 只需对该仓库有 Contents 写权限。
未配置时跳过通知。Android 仓库没有定时检查，请优先重发带原标签的通知。
手动构建的渠道选择与版本核对步骤见 [Android 分发说明](android-distribution.md)。

这个入口只向当前仓库的 `origin` 写入内容。它不会根据 tag 查找来源分支，也
不会向其他远端或固定名称的分支推送。

### 外部 tag

直接向当前仓库推送合法 tag 也会触发 `release-build.yml`。这个入口验证 tag
格式、tag 指向的提交和 checkout 结果，只读取 tag 对应的代码，不修改任何分支。
创建并推送 tag 前，确认目标提交已合入目标分支，版本文件和 `CHANGELOG.md`
已按需更新。

默认分支包含 `prepare-release.yml` 时，可运行[发布准备](#发布准备)任务自动更新
版本文件和 `CHANGELOG.md`。共享构建由发布准备任务或 tag 触发。

## 版本与 Release 类型

| tag 格式 | 注入版本 | GitHub Release |
| --- | --- | --- |
| `vX.Y.Z` | `X.Y.Z` | 普通 Release |
| `vX.Y.Z-alpha.N` | `X.Y.Z-alpha.N` | prerelease |

两种 Release 都会直接发布，不创建 draft。发布准备任务验证 tag 并取得提交 SHA；
校验、打包都从该提交检出，发布前再次检查 tag 是否仍指向该提交，确保版本注入、
产物名称和 Release tag 对应同一个提交。
tag 验证后，发布流水线会在同一 tag 上运行 Python 格式与回归测试、Actionlint、
前端回归测试和构建；通过后才启动各平台打包。任何检查或打包失败都不会创建
GitHub Release。

发布准备流程会将 changelog 写入所选分支。外部 tag 入口只在 workflow 工作区生成
Release 正文和带当前版本块的 `CHANGELOG.md`，并将后者放入打包产物，不写回
仓库分支。

## 发布说明

[更新日志生成器](../scripts/changelog_generator.py)按本次发布范围读取主线变化。
直接提交优先使用自己正文中的 `Changelog:`，没有说明段时使用去除格式前缀的标题。
普通 merge 连同它引入的分支提交作为一项，通过实际合并 SHA 核验 PR。
squash 和 rebase merge 使用合入后实际进入主线的 SHA 查询 GraphQL
[`associatedPullRequests`](https://docs.github.com/en/graphql/reference/commits#commit)，
只接受唯一已合并且属于当前仓库的引入 PR。成功查询但没有 PR 与查询失败分别处理，
不将 PR 标题、作者、时间、原提交数量或 rebase 前的 SHA 作为分组依据。

生成器先确认 PR 的完整变化，再执行单提交的分类和跳过规则，因此末尾的 CI 或
build 提交不会遮住整个 PR 的说明。同组提交必须沿真实父链连续，最后一个 SHA
必须等于 PR 的合并 SHA，最早提交的前驱必须成功查询且不属于同一 PR。
此外，PR 的完整文件清单、文本差异、增删行数和目标 blob 必须与整组提交前后的
实际差异一致。
线性 PR 的整体说明仅用于可核对完整差异的普通文本文件，修改前后仍存在的文件
均须为 Git 模式 `100644`；已有可执行文件只改文字时也逐提交回退。
生成器还读取 PR 的完整 diff，核对文件范围并拒绝模式、二进制或重命名变化，
防止关联缺失的前面提交只修改文件模式而被文本 patch 漏过。
比较只忽略 hunk 头中范围数字之后的函数或类名展示标签，保留范围数字、
实际上下文、增删内容和空白；两端 diff 工具的展示标签差异不影响确认结果。
文件列表分页不完整、超过接口上限、文本 patch 缺失或截断，以及二进制、重命名、
文件模式变化，都不能作为完整变化的证据，生成器报告限制并逐提交回退。
这项差异核验也防止前面某条提交的关联结果缺失时，将后面一部分误当成完整 PR。
发布基线切入组内、发布末端尚未包含整组、成员关联失败或不唯一时同样回退。

说明优先采用对应 PR 正文中的唯一有效 `Changelog:` 段，再采用提交正文中
保留的说明段；均无有效说明时，旧提交继续使用去除格式前缀的原提交标题。
PR 中的代码示例和 HTML 注释不作为说明，空段或重复标记也不作为有效摘要。
生成器只提取这一段，空行、后续标题或元数据字段结束该段。
新 PR 将该段作为 Summary 第一段，后续内容承接它解释问题与方案。

有有效摘要且完整变化能够确认的 merge、squash、rebase merge PR 只生成一个条目，
保留所有实际成员提交的贡献者。没有有效摘要时，普通 merge 继续读取分支普通提交，
线性提交各自使用自己的说明或标题，不把 PR 整体说明复制到每个 commit。
分类沿用约定式类型与中文关键词规则，
PR 摘要按 PR 标题分类，旧条目按原提交标题分类，原有跳过规则继续生效。
GitHub API 不可用时报告降级并使用 Git 中已有的说明或标题，不阻止旧提交发布。

本次范围内的完整 revert 只有在目标归属及完整逆向差异均能确认时才抵消两项变化。
撤销普通 merge 时一并抵消它引入的分支内容；通过另一个 PR 合入的完整撤销同样处理。
撤销的撤销恢复原变化。目标已经在比较基线中时保留撤销条目；有明确目标但
逆向差异无法完整确认时保留条目并报告限制。没有明确目标的手工回退同样保留条目，
不从标题猜测功能已被撤销。
差异核对保留位置、空白、文件模式与二进制内容，只有对象摘要元数据不参与比较。
完整撤销 rebase PR 的全部实际变化时抵消整体条目；只撤销组内一部分时，
仅按仍保留的提交生成条目。有明确组内目标但不能确认完整撤销时，展开该 PR，
保留各提交及撤销说明，不继续展示原来的整体摘要。

发布准备将生成的版本块写入 `CHANGELOG.md`；同一版本已经有记录时，后续构建
直接读取该版本块作为发布说明。外部 tag 没有现成版本块时生成新块，
仍只写 workflow 工作区与产物。读取 PR 的元数据准备任务及其可复用 workflow
调用入口授予 `pull-requests: read` 权限，其他构建任务继续沿用原有权限。

[发布说明回归](../scripts/tests/changelog_release_tests.py)通过真实临时 Git 历史与离线
API 输入验证直接提交、PR 摘要、普通 merge、单条与多条 rebase、完整和部分撤销、
恢复、发布边界、关联缺失与分页限制、旧标题回退、贡献者及已保存版本的复用；
[原有回归](../scripts/tests/changelog_generator_tests.py)保留分类、版本基线与旧正文的兼容检查。

## 平台矩阵

| 平台 | runner | PyInstaller spec | 产物 | 架构与运行检查 |
| --- | --- | --- | --- | --- |
| Android ARM64 | `ubuntu-24.04` | 无（复用宿主运行环境） | `.zip` | 程序包结构与宿主协议检查 |
| Windows x64 | `windows-latest` | `webui_zip.spec` | `.zip` | PE x64 |
| Linux x64 | `ubuntu-24.04` | `webui_zip_for_linux.spec` | `.tar.gz` | `file` x86-64、`ldd`、GUI 冒烟 |
| Linux ARM64 | `ubuntu-24.04-arm` | `webui_zip_for_linux.spec` | `.tar.gz` | `file` aarch64、`ldd`、GUI 冒烟 |
| macOS ARM64 | `macos-15` | `webui_zip_for_macos.spec` | `.dmg` | `file`、`lipo`、`otool`、`codesign --verify`、GUI 冒烟 |

产物统一使用以下名称：

```text
arknights-mower_<version>_android_arm64.zip
arknights-mower_<version>_windows_x64.zip
arknights-mower_<version>_linux_x64.tar.gz
arknights-mower_<version>_linux_arm64.tar.gz
arknights-mower_<version>_macos_arm64.dmg
```

Release 任务在全部平台构建成功后附加五个 Mower 产物，并生成统一的 SHA-256 清单
`SHA256SUMS`。

## 构建检查

- 三个桌面平台的主程序和多开管理器[共用一份 Python 模块归档](../.agents/notes/implemented/process/2026-12-30-shared-desktop-pyz.zh.md)。
  `server.py` 和 `webview_ui.py` 随项目源码单独分发，避免只修改入口逻辑就触发 OTA 重发整个归档。
  每个入口都可以单独与运行目录一起复制。升级 PyInstaller 时需要分别验证两个入口的启动和独立更新。
- 三个平台的构建都在安装依赖之后、PyInstaller 打包之前运行
  `scripts/prune_opencv.py`，移除 OpenCV 中不使用的 videoio FFmpeg 插件和
  级联分类器数据。脚本先把候选文件移到暂存目录并冒烟调用核心识别 API，通过
  后才真正删除，失败则回滚。
- Windows 构建下载并校验固定版本的 UPX，PyInstaller 通过 `PATH` 使用它压缩
  支持的 PE 文件。构建在打包前检查 PE 架构、共享归档和原生库加载，分别运行两个入口的
  `--repair-permissions --help`，然后用 Deflate 级别 9 生成 ZIP。
- Android 构建在中间镜像中检查 Python 扩展和随包共享库，只对含调试段的文件移除调试信息。
  导出前在最终的 ARM64 镜像中验证原生依赖。
- Linux 构建将随包原生库中的 DWARF 调试信息单独上传到该次构建的 Actions 构件，
  在独立包里保留调试文件名及其校验值。调试符号的[加载方法](../docs/cookbook/packaging.md#3-linux)
  适用于相同版本和架构的同一次构建。构建检查主程序、`CHANGELOG.md` 和必要资源，
  验证 ELF 架构及动态库解析结果。解包后检查共享归档，并运行多开管理器的帮助命令。
  构建流程在 Xvfb 中启动解包后的主程序，使用独立数据目录，
  等待实例登记为就绪且对应端口的主窗口可见，并核对 HTTP 首页内容与包内 `index.html` 一致。
  启动画面或托盘等桌面子进程在检查期间抛出未处理异常时，构建失败。
- macOS spec 显式收集 pywebview Cocoa 后端依赖和当前 wheel 中存在的
  onnxruntime 动态库。打开 DMG，将 `arknights_mower` 文件夹拖到旁边的 `Applications` 快捷方式，
  即可同时安装两个应用。打开文件夹中的 `mower.app` 启动单实例，打开 `manager.app` 启动多开管理器。
  只用单实例时，也可单独拖入 `mower.app`。多开管理器调用同目录的 `mower.app/Contents/MacOS/manager`，
  因此更新 `mower.app` 时也会更新管理器。DMG 根目录保留指向 `arknights_mower/mower.app`
  的隐藏符号链接，供已安装的更新器读取版本并提取主应用。
  构建任务检查两个应用的默认入口，分别启动并通过 `MOWER_DATA_DIR` 将配置、日志和数据库
  隔离到 runner 临时目录，随后检查目录结构、Mach-O 架构、外部动态库和 ad-hoc 签名。

任意架构、动态库或冒烟检查失败时，对应构建任务失败，Release 任务不会执行。
PyInstaller 只在 Windows 使用 UPX；Linux 不执行 UPX 压缩，macOS spec 也显式
关闭 UPX，避免破坏 Mach-O 的 ad-hoc 签名。

## 签名与系统依赖

产物均未使用受信任发行证书：

- Windows 不使用商业证书、SignPath、MSIX 或自签证书。首次运行可能出现
  SmartScreen 提示。
- macOS 不使用 Developer ID、notarization 或 stapling。PyInstaller 只进行
  ad-hoc 签名，首次运行可能被 Gatekeeper 拦截，需要在「隐私与安全性」中手动
  允许。冻结版运行数据默认写入
  `~/Library/Application Support/arknights_mower`，不会修改 DMG 中只读的应用包
  或破坏应用包的资源签名。
- Linux 产物在 Ubuntu 24.04 上构建，要求运行环境提供兼容的 glibc、`libzbar0`、
  `libgl1`、`libglib2.0-0`、`libgtk-3-0` 与
  `libwebkit2gtk-4.1-0`。
- macOS 产物不打包 `zbar`，二维码识别需要运行环境通过 Homebrew 安装
  `zbar`。缺少 `zbar` 不影响主程序启动。

workflow 不读取代码签名 secrets。

## Windows ARM64

当前平台矩阵不包含 Windows ARM64。
[`opencv-python-headless==5.1.0.95`](https://pypi.org/project/opencv-python-headless/5.1.0.95/)
已提供 `win_arm64` wheel。仓库锁定的 [`rjieba==0.2.2`](https://pypi.org/project/rjieba/0.2.2/)
仍缺少该平台的 wheel，现有依赖安装步骤无法产出完整的 Windows ARM64 构建。

在依赖提供对应 wheel，或者仓库确定并验证固定版本的源码构建方案之前，
Windows ARM64 继续暂缓，避免它阻塞其他平台的 Release。

## 分发边界

这套流程只创建当前仓库的分支提交、tag 和 GitHub Release。Android 热更新包（含配套 Python 解释器和依赖）由本仓库构建；发布说明提供 Android 仓库的 APK 与 Python 接口下载链接，不转存 APK，不向外部仓库写入内容，详见 [Android 发行兼容](android-distribution.md)。现有 `.github/workflows/python-publish.yml` 仍是独立的
PyPI 发布流程，发布准备任务不会显式调用它。

## Linux 独立包的窗口后端与宿主依赖

上面各节描述跨平台构建与 Release 流程，这里补充 Linux 独立包运行时窗口后端的
两层依赖，以及各发行版的宿主安装命令。

### 窗口后端

| 平台 | 独立包窗口后端 | 依赖 |
| --- | --- | --- |
| Windows | `webview.platforms.edgechromium` | WebView2 |
| macOS | `webview.platforms.cocoa` | PyObjC |
| Linux | `webview.platforms.gtk` | PyGObject（`gi`） |

pywebview 在 Linux 上的默认调度是先试 GTK（`webview.platforms.gtk`），失败再试
Qt（`webview.platforms.qt`）。`KDE_FULL_SESSION` 或 `PYWEBVIEW_GUI=qt` 时反过来。

Linux **独立包**只随包分发 GTK 后端的 Python 依赖（`gi`/PyGObject），Qt 后端
（`qtpy` + PyQt/PySide）刻意不收集：它不是默认路径、体积也大。因此 Linux 独立包
一律走 GTK；Qt 版只能在源码运行时使用。

### 构建机依赖

构建机（运行 PyInstaller 的机器）需要在打包前安装 PyGObject 与 GTK/WebKit2 的
gir typelib，否则 `webui_zip_for_linux.spec` 收集不到 `gi`：

```bash
# Debian / Ubuntu
sudo apt install python3-gi python3-gi-cairo python3-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 gir1.2-soup-3.0 gir1.2-ayatanaappindicator3-0.1 libgirepository1.0-dev
```

如果使用 venv，需要用 `--system-site-packages` 创建以便看到系统 PyGObject，或在
venv 中 `pip install pygobject`（后者需先安装编译依赖）。

### 宿主运行依赖

宿主（运行独立包的机器）为窗口提供 GTK/WebKit2 原生库与 GIR typelib，为主程序和多开管理器的托盘提供 AppIndicator3 或 AyatanaAppIndicator3。以下命令安装窗口依赖和 Ayatana 托盘依赖：

```bash
# Debian / Ubuntu
sudo apt install libgtk-3-0 libwebkit2gtk-4.1-0 gir1.2-webkit2-4.1 gir1.2-gtk-3.0 gir1.2-soup-3.0 gir1.2-ayatanaappindicator3-0.1

# Fedora
sudo dnf install webkit2gtk4.1 gobject-introspection gtk3 libayatana-appindicator-gtk3

# Arch Linux
sudo pacman -S webkit2gtk-4.1 gobject-introspection libayatana-appindicator
```

说明：Debian 的 `gir1.2-webkit2-4.1` 依赖 `libwebkit2gtk-4.1-0`，`gir1.2-gtk-3.0`
依赖 `libgtk-3-0`，`gir1.2-soup-3.0` 依赖 `libsoup-3.0-0`，传递依赖会随之安装。
Fedora 的 `webkit2gtk4.1`、`gobject-introspection` 和 `gtk3` 分别提供 WebKit2、GObject 内省和 GTK3。

## 直接部署的默认 MAA 与 ADB 配置

新配置的 MAA 目录保存为 `@app/MAA`，使用时解析为全局 Mower 数据目录下的 `MAA`，遵循 `MOWER_DATA_DIR`，不随实例保存路径改变。macOS 的连接预设为 `CompatMac`，Windows 和 Linux 为 `General`。只有缺失的配置项会使用默认值；用户已有路径、预设和显式保存的空字符串都保留。

- macOS 安装包包含官方 Platform Tools 36.0.0 的 ADB 和许可证，下载包按固定 SHA-256 校验。源码部署可运行 `python scripts/prepare_macos_adb.py` 准备同一版本。
- Linux x64 / ARM64 独立包包含构建机对应架构的 ADB、其动态依赖和许可证；构建机需安装 `adb` 与 `patchelf`。独立包优先使用内置 ADB，源码部署依次使用 `MOWER_ADB_BIN` 或系统 `PATH` 中的 `adb`，都不存在时留空。
- Windows 不额外打包 ADB；如果包内已有 `platform-tools/adb.exe` 则作为默认值，否则留空。

内置 ADB 的配置保存为 `@internal/platform-tools/adb`（Windows 为 `adb.exe`），使用时解析到当前程序资源目录。这样从 DMG 移入 Applications 或移动 Linux 安装目录后，无需重新填写内置 ADB 路径。MAA 连接、预设读取、程序和资源的检查 / 更新均解析这些目录别名，配置文件保留原别名。已有绝对路径、普通相对路径、命令名称和空字符串原样保留；需要随程序移动时，可手动将内置 ADB 配置改为上述别名。

更新 Mower 本身会替换程序和包内 ADB，保留全局数据目录中的 `MAA`；只有执行 MAA 下载 / 更新时才修改 MAA 的安装内容。

上述配置用于直接部署。Docker 继续沿用现有镜像构建和 entrypoint 写入路径的行为。

macOS 的 GUI 冒烟检查除确认进程存活外，还等待多开管理器实际加载实例列表；未出现就绪标记即失败。macOS / Linux 发布检查同时运行内置 `adb version` 并核对目标架构和动态依赖。
