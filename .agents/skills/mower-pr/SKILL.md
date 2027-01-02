---
name: mower-pr
description: 为 Arknights Mower 编写或更新中文 PR 标题和正文，从最终改动筛选审阅所需事实，说明方案、实际证据、重要缺口及影响恢复。仅在准备或更新 PR 说明时使用。
---

# Mower PR

根据用户要求、实际 base 和 head、完整 diff 及验证结果撰写中文 PR。更新已有 PR 时先读原文，以最终改动为准。只请求草稿时不发布。

## 标题与正文

按[共享标题规则](../mower-commit/SKILL.md#title-rules)概括整个 PR。沿用[项目文风](../mower-prose-standard/SKILL.md)。敏感内容遵守[公开披露范围](../mower-prose-standard/SKILL.md#public-security-metadata)。

按以下顺序使用三个二级标题。小改动每栏可只写一句。多项变化可用短标签、列表或对照表。复杂依赖适合用图说明。需要示例时参考[正文模板](assets/pr-body.md)。

- **Summary（改动与方案）** 说明对象、前后变化和必要取舍。修复说明触发条件、原因和后果，文档改动说明具体要求或操作怎样变化。需要发布说明时按[Changelog 规则](../mower-commit/SKILL.md#changelog-rules)写在首段。
- **Evidence（验证与评审）** 对应主要变化说明验证条件、实际观察、失败与重要缺口。比较前后结果时注明各自的版本和共同输入。区分源码判断、已有材料和实际执行结果。
- **Merge Danger（影响与回退）** 说明影响范围和恢复方法。已有数据、已发布产物或未纳入 diff 的外部操作如需单独恢复，写清条件、步骤和不可逆后果。

直接核对事实与原始依据。普通撰写和多轮更新均可在当前会话完成。[独立交接评估](evals/README.md)仅用于专门测试不同写作阶段的事实保留情况。

## 发布与核对

用指向审阅版本的可访问链接引用仓库文件。创建或编辑 PR 前按[检查表](../mower-pre-push-checks/SKILL.md#2-select-checks-by-surface)校验标题与正文。格式检查无法判断事实是否完整。

用户和当前环境都未指定 PR 状态时，默认发布为可审阅状态。回读远端标题、正文及 head，核对与成稿一致并复查元数据。按[验证与报告要求](../../AGENTS.md#4-verification-and-reporting)确认当前 CI 与评审状态。
