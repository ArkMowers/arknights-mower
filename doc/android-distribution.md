# Android 发行兼容

Windows、macOS、Linux 沿用现有实现。Android 宿主设置 `MOWER_ANDROID=1`，提供 `mower_android` 中的设备控制、配置接管与 MAA 适配器；Python 在 Linux 用户空间运行，Android 动态库由原生服务加载。

## 发布职责

| 内容 | 构建和发布来源 | Android 更新方式 |
| --- | --- | --- |
| Mower 程序、共享 WebUI、随程序资源及 Python 解释器/依赖 | 本仓库 Release 的 `arknights-mower_<version>_android_arm64.zip` | 共享软件更新页面，宿主校验后切换程序目录，重启 Mower 服务生效，无需重装 APK |
| MAA 核心、MAA 资源 | MAA 官方仓库 | 四端共用正式／公测渠道版本接口，从相同目标版本选择官方 Android ARM64 组件；资源使用官方 MaaResource |
| APK、MAA Python 兼容接口 | [arknights-mower-android](https://github.com/ALEXsun0/arknights-mower-android) Release | APK 使用系统安装器；Android 的检查 MAA 更新同时检查接口，仅内容变化时提示；也可手动导入，不要求升级 APK |

Android 使用官方源。不显示源选项和 CDK，已有 CDK 不影响官方默认源，后端拒绝 Mirror 的核心、资源和 CDK 查询。其他三端保持原有 Mirror 功能。缺少官方 Android 核心时明确失败，不回退 Linux 包。

APK 与 Mower 分别更新。当前 Mower 更新包要求 [Android APK v0.2.23](https://github.com/ALEXsun0/arknights-mower-android/releases/tag/v0.2.23) 或更新版本（versionCode ≥ 43）。从旧 APK 更新时，宿主会拒绝安装 Mower 更新包并提示先更新 APK。该版本提供 MAA 停止确认所需的限时桥接查询和限时退出游戏接口。

## Mower 更新包协议

`scripts/build_android_runtime.py` 在 Debian bookworm ARM64 镜像内构建 Python 3.12 与当前 `requirements.in` 的依赖（排除桌面 GUI，OpenCV 使用 headless 版本），真实导入关键原生依赖后导出 rootfs。`scripts/package_android.py` 使用已注入版本、构建后的共享 WebUI 和该运行环境生成 ZIP。Android ZIP 必须包含运行环境，缺少时打包失败。

根目录包含 `mower-android.json`、`mower/` 应用内容和 `python-runtime.zip.xz`。内层为 XZ 压缩的 ZIP，包含 Python 解释器、标准库、第三方依赖、Linux 共享库、证书及许可证，不含 `mower_android` 宿主、MAA 核心/接口、Mower 本体或用户配置。符号链接保存在 `.symlinks.json`，宿主在解压普通文件后恢复；绝对链接目标按 rootfs 内路径解释。`runtime.unpacked_size` 是内层 ZIP 全部文件解压后的总字节数（含 symlink 清单，不含最终恢复的链接）。

清单字段为 `kind="mower-android"`、`format=2`、`min_apk=43`、`version`、`revision`、`runtime_api=1`、`python="3.12"`、`platform="android"`、`arch="arm64"`，以及 `runtime={"file":"python-runtime.zip.xz","sha256":"…","unpacked_size":…}`。Python 小版本由实际归档的解释器名称取得。`runtime_api` 仅标识原生桥接协议，独立于 Python 依赖版本。`requirements.txt` 供审查，手机不执行 pip 安装。

ARM64 PR CI 与正式发布都真实构建 Python 环境、运行原生依赖导入冒烟测试，并校验内外层 ZIP、解释器 ELF 架构、运行环境 digest、版本及必备文件；本仓库不构建 APK。

宿主负责检查来源/digest、清单版本和兼容协议，将包解压到独立版本目录，验证成功后原子切换；不得覆盖正在运行的程序、宿主接口或用户数据。不兼容/损坏包保留当前版本。热更新指无需重装 APK，已加载的 Python 模块需重启 Mower 服务生效。

软件更新共用 `SoftwareUpdate` 页面和 `/software-update/*` API。宿主在 `app.extensions["software_update_provider"]` 注册相同接口的 Release 更新器，报告当前 **Mower** 版本并选择本仓库的 Android ZIP；APK 更新属于原生应用设置。未注册时继续使用桌面更新器，认证与同源检查共用原有蓝图。

## 独立 APK 下载与自动构建

本仓库每次 Release 都构建并校验 Android Mower 热更新 ZIP，生成的发布说明包含 [Android APK 与 Python 兼容接口下载链接](https://github.com/ALEXsun0/arknights-mower-android/releases)。不下载、转存或附带 APK / Python 兼容 ZIP，也不依赖 Android 仓库接口可用才能完成主仓库发版。

主仓发布完成后向 Android 仓库发送 `mower-release` 通知，用 `client_payload.tag` 指定本次版本。Android 仓库从默认分支构建宿主，使用该标签对应的 Android 完整更新包和 MAA 官方 Android ARM64 组件。若指定版本或附件不可用，构建停止。Android 仓库没有定时检查。

通知失败时，优先重新发送带原标签的 `mower-release` 通知。若只能手动运行 Android APK 工作流，默认的 `alpha` 会选取 Nightly。请选择 `mower_channel=beta`，先用 `publish=false` 核对构建计划中的 Mower 标签，确认目标仍为主仓最新发行后再用 `publish=true` 发布。手动运行每次都会重新选版。若主仓已有更新的发行，手动选择 `beta` 无法锁定原标签。若最新普通版 APK 已内置更高版本的 Mower，工作流会拒绝旧标签通知。各渠道的选版规则见 [Android 独立发行](https://github.com/ALEXsun0/arknights-mower-android/blob/main/docs/release-ci.md)。

APK 与主仓更新包异步发布。已有兼容宿主的用户可直接更新 Mower。仅内置组件变化时，相同宿主的用户不会收到 APK 升级提示。

使用「Prepare Release」前应确保包含 Android 打包流程的 PR 已合并至所选分支。发布准备通过 `workflow_call` 显式进入构建流程。跨仓库通知所需权限见[跨平台发布说明](release-platforms.md#发布准备)。

四端更新兼容任务共用 `update` 触发条件，手动运行或无法判定文件范围时保留完整检查。普通 WebUI 修改由公共前端任务验证；相关更新路径及正式发版仍验证真实 Android 归档。

仅 Android 的 MAA 检查会并行检查 MAA Python 兼容接口；两项失败独立显示，接口按内容摘要判断更新，手动导入或恢复后立即重新判断。其他三端不显示该接口组件，也不发起相关请求。

手机的唤醒、静音、后台恢复、局域网和日志设置由原生应用提供，不新增 Android WebUI 页面。
