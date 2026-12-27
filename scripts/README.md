# 仓库工具脚本

这里包含文档检查、构建打包和资源维护工具。按当前任务选择脚本；生产行为入口见[后端地图](../arknights_mower/README.md)。

| 任务 | 入口 | 验证与边界 |
| :--- | :--- | :--- |
| 文档与决策结构、引用、禁用词及 Agent 指令检查 | [verify_governance.py](verify_governance.py)；内部调用 [Note 检查](verify_agent_note_format.py)、[链接检查](verify_doc_links.py)、[术语检查](verify_glossary_alignment.py)、[Agent 指令检查](verify_agent_instructions.py) | [治理回归](../arknights_mower/tests/verify_governance_tests.py)；检查范围见[代理验证流程](../.agents/AGENTS.md#4-verification-and-reporting) |
| Android 运行环境与热更新包 | [build_android_runtime.py](build_android_runtime.py)、[package_android.py](package_android.py)、[check_android_package.py](check_android_package.py) | [运行包回归](tests/android_release_tests.py) |
| Android 发布链接衔接 | [sync_android_release.py](sync_android_release.py) | [发布流程回归](tests/release_workflow_tests.py)；链接独立 Android 宿主的发行页面 |
| macOS ADB 与应用包检查 | [prepare_macos_adb.py](prepare_macos_adb.py)、[check_macos_app.py](check_macos_app.py) | 按实际产物和平台验证打包结果 |
| 识别模型合并与版本注入 | [collapse_recognition_models.py](collapse_recognition_models.py)、[inject_version.py](inject_version.py) | 修改前检查实际构建调用者和输出文件 |
| 重跑未分配到 runner 的 macOS 兼容性检查 | [rerun_unacquired_macos.py](rerun_unacquired_macos.py) | [重试判定回归](tests/rerun_unacquired_macos_tests.py)；只在注解证明作业从未拿到托管 runner 时重跑该作业。延迟到达的旧尝试不重跑；已关闭、已合并或 head 已更换的拉取请求不重跑；定时检查继续处理 12 小时内仍失败的运行 |

文档检查从仓库根目录执行：

```bash
python scripts/verify_governance.py --base <comparison-commit>
```

分支审查使用真实比较提交；输出只说明机械检查的结果。修改过程中可加 `--quick`：禁用词和 issue 编号扫描只覆盖相对比较提交有改动的文件，术语表、保留来源或扫描脚本有改动时自动扫描全部文件；其他检查始终覆盖整个仓库，CI 始终完整运行。只有 `python3` 的环境用 `python3` 执行同一命令。

[Agent 指令检查](verify_agent_instructions.py)核对 `.claude/skills/` 中生成的 Claude Code 技能入口是否与 `.agents/skills/` 一致（新增、改名或修改描述后执行 `python scripts/verify_agent_instructions.py --write` 重新生成），按 [instruction_budgets.json](instruction_budgets.json) 检查 `AGENTS.md` 与 `SKILL.md` 的篇幅，拒绝原地修改已归档的决策记录，并列出只改了英文或中文一侧的决策记录与术语表。

构建、生成和发布脚本会产生或更新产物，查看脚本及其工作流调用者后再用于对应任务。

<a id="formal-text-checks"></a>
## 正式文本检查

术语来源为 [Arknights Mower 项目术语表](../CONTEXT.zh.md)及其[英文版](../CONTEXT.md)，它们定义业务概念、项目文档名称和开发、文档用语。共享写作方法见 [mower-prose-standard](../.agents/skills/mower-prose-standard/SKILL.md)。

`verify_governance.py` 检查 notes、docs、后端与前端注释，以及 skills、模板和根指令，跳过已冻结的归档决策记录。既有业务避免用语始终检查。开发与文档用语从比较提交与 HEAD 的共同祖先到当前工作区检查新增行，包含暂存、未暂存和未跟踪文件。共同祖先早于对应规范的历史兼容起点时，从该起点检查新增行。尚未合入的上游变化不计为当前分支的新增文字。未指定比较提交时使用 HEAD，非 Git 目录检查全部文本。既有开发表述单独报告，不能据此声称全文没有避免用语。

Issue 编号检查覆盖上述范围的 Markdown、注释和 docstring，也覆盖根目录 Markdown、Python 文件、`scripts/` 和 `.github/` 中相同类型的文本。YAML 文件只检查注释。决策记录中的编号由 Note 检查负责，目录指南也纳入 issue 编号检查。本地 Markdown 链接的锚点、样式声明或明确标为颜色的 CSS 值不计作编号。默认扫描范围排除发布历史文件 `CHANGELOG.md`。

<a id="policy-comparison-history"></a>
### 规范生效前的历史兼容

[governance_baselines.json](governance_baselines.json) 保存旧格式规范和开发、文档用语规范上线前的固定提交，分别供 [Note 检查](verify_agent_note_format.py)和[术语检查](verify_glossary_alignment.py)使用。长期分支的比较提交可能早于规范上线；检查器先取比较提交与 HEAD 的共同祖先，再在共同祖先早于相应起点时使用该起点判断新增内容。较新的共同祖先继续作为比较起点。两个固定提交分别保留各自规范上线前的历史，不随分支 HEAD 移动。

原始比较提交继续决定[决策记录引用检查](../.agents/notes/README.md#references-and-verification)的变化范围。文档结构、链接、既有业务避免用语及完整 PR 标题正文仍执行原有检查。检查器验证配置中的两个起点，即使未指定比较提交也会拒绝格式无效、提交不可用或起点不属于 HEAD 历史的配置；比较历史无法确定时同样失败。未带起点配置的隔离测试仓库沿用其指定比较提交。

[文档 CI](../.github/workflows/docs-consistency.yml) 保留完整 Git 历史，并在 PR 事件中检出源分支的 head 提交，使共同祖先与本地三点比较一致。GitHub 默认合并预览提交包含目标分支 tip，会将目标分支自身误用为共同祖先，导致长期分支的规范起点无法比较。push 和手动事件继续检查该事件的提交。治理单元测试使用隔离仓库验证成功场景，并单独验证浅克隆缺少规范起点时实际 CLI 明确失败。

PR 标题或正文每次编辑前，将完整成稿存为含 `title`、`body` 字符串的 JSON 并执行：

```bash
python scripts/verify_pr_metadata.py --pr-json <draft.json>
```

该入口检查中文标题的类型、可选英文 scope、冒号及结尾格式，要求 Summary、Evidence、Merge Danger 三个栏目各出现一次且依次排列，拒绝空栏目与正文模板残留。代码块和 HTML 注释中的示例标题不计为正文栏目；术语扫描仍覆盖代码块与反引号内容。scope 是否适合实际改动、事实覆盖及展示关系由 Agent 按写作规则复核。

发布后用 `gh pr view <PR> --json title,body,headRefOid` 回读，再对保存的 JSON 执行同一入口。`verify_governance.py --pr-json <draft.json>` 可同时检查仓库与成稿。CI 从事件载荷读取完整标题正文，`edited` 事件也执行同一格式和术语检查；GitHub 正文为 null 时按空正文检查并报告缺少栏目，其他非字符串正文仍报错。正文直接作为数据读取，不插入 shell 命令。单独调用 `verify_glossary_alignment.py --pr-json` 仅检查术语与原文标记，适用于非 PR 的正式文本扫描。

保留的历史原文和测试反例通过 [prose_sources.json](prose_sources.json) 标注种类、用途、文件行范围、不可变来源文件链接及规范化换行后的 SHA-256。只有摘要匹配的范围保留原词，周围正文继续检查；新增来源先核实原文，不能借标记保留当前推荐中的避免用语。程序核对标记、范围和内容摘要，来源是否相关、是否确为历史引用或反例仍需审阅。真实代码标识保持原名；程序扫描代码注释和 docstrings，代码字符串和标识本身不作为正文。

真实 Python 标识的正文引用可使用 `code-identifier` 来源记录，补充 `identifier` 与 `source_path`。程序静态核对声明，只保留该范围中完全相同的行内代码标识，周围文字继续检查；不导入业务模块。其他语言或无法静态确认的引用仍须人工判断，不能用反引号整体豁免。

PR 正文中确需保留来源原文时，用单独的 `<!-- mower-prose-source {JSON} -->` 和 `<!-- /mower-prose-source -->` 包围原文。JSON 提供相同的 `kind`、`label`、`source`、`sha256`，代码标识另提供上述两个字段；行范围由标记确定。摘要按两条标记之间的原文计算。标题没有来源范围豁免；正文周围的正式文字及标记中的说明继续检查。标记必须成对且不能嵌套。

扫描不判断主体是否明确、标题是否代表完整范围或新业务概念是否需要词条。Agent 按共享写作方法完成这些判断；实际词条改动仍须按根指令展示中英文 diff 并取得明确批准。
