---
name: mower-commit
description: 为 Arknights Mower 编写中文 Git commit 说明，并按已有授权提交改动或合并 PR。编写普通 commit 说明、创建提交或执行 PR 合并时使用；不用于代码修复、代码评审或单独编写 PR 说明。
compatibility: Requires an Arknights Mower checkout and its repository contracts; this is a repository-local skill, not a standalone distribution.
---

# Mower Commit

根据用户请求、最终 diff 和验证结果撰写中文提交说明。只请求文案时交付草稿。执行提交或合并须在授权范围内。

## 提交范围

核对工作区、暂存区和未跟踪文件，保留无关改动及其暂存状态。按实际提交范围确认对象、操作和前后差异。独立变化按需拆分。可直接根据暂存 diff 撰写，无需另建交接材料或启动独立写作会话。

沿用[项目文风](../mower-prose-standard/SKILL.md)和已有业务称呼。涉及敏感信息时，拟定分支名和提交说明前先核对[公开披露范围](../mower-prose-standard/SKILL.md#public-security-metadata)。

<a id="title-rules"></a>
## 标题规则

commit 标题概括该次提交，PR 标题概括整个 PR。使用 [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/) 格式 `<type>(<scope>): <中文描述>`，冒号后一个空格，末尾不加句号。

- type 按主要目的选用 `feat`、`fix`、`docs`、`style`、`refactor`、`perf`、`test`、`build`、`ci`、`chore` 或 `revert`。scope 沿用项目中对应的英文名称，无合适范围时省略括号和 scope。
- 用动词和具体对象概括主要变化。修复说明触发条件和实际问题，新增功能说明支持的操作，维护改动说明维护对象怎样变化。只保留辨认变化所需的细节，避免罗列文件、实现步骤和临时标记。

<a id="commit-body"></a>
## 正文与提交

标题能说清的改动只写标题。必要时补充原因、取舍、兼容条件、重要验证缺口或恢复要求。按[检查范围](../mower-pre-push-checks/SKILL.md#2-select-checks-by-surface)验证。提交前对照完整暂存 diff 核实说明，提交后核对生成的 commit 及工作区状态。

<a id="changelog-rules"></a>
## 发布说明

需要进入更新日志时，用一句简短的中文说明读者能观察到的主要变化。保留必要条件，修复类说明实际故障。区分已验证的结果和预期收益。

- 通过 PR 合入时，在 Summary 首段以 `Changelog: ` 开头，同一行写说明，段后留空行。更新 PR 时按最终改动核对。
- 直接提交时可在正文首段使用同一格式。生成器优先读取合并 PR 的说明，再读取 commit 正文，缺失时使用去除格式前缀的标题。详见[跨平台发布说明](../../../doc/release-platforms.md#发布说明)。

<a id="pr-merge"></a>
## PR 合并

仅在用户授权合并后执行。核对当前 head、未解决评审、批准状态和必需检查。必需检查全部成功后，按仓库配置或用户指定的方式合并，用已核验的 head SHA 固定目标。

除非用户指定合并说明，保留 GitHub 默认标题、正文和 PR 引用。CLI 省略 `--subject` 和 `--body`，REST 请求省略 `commit_title` 和 `commit_message`，不要传空字符串。合并后核对 PR 状态、合并提交 SHA 和实际说明。
