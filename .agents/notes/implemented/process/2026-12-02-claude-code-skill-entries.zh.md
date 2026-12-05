---
format: decision
title: 生成 Claude Code 技能入口
status: implemented
category: process
date: 2026-12-02
---

# 生成 Claude Code 技能入口

## 问题

仓库技能位于 `.agents/skills/`，通过 Agent 指令中的链接访问。Claude Code 只从 `.claude/skills/` 列出项目技能，因此其会话中看不到任何 Mower 技能；"用 mower-pr 编写 PR 说明"这类规则只能依靠 Agent 先打开正确的链接。未启用符号链接支持时，Git for Windows 把符号链接检出为普通文件；部分 Agent 会话还通过挂载的驱动器读取 Windows 克隆。

## 决策

[verify_agent_instructions.py](../../../../scripts/verify_agent_instructions.py) 带 `--write` 运行时，为每个技能生成 `.claude/skills/<name>/SKILL.md` 入口。入口从技能的 frontmatter 复制 `name`、`description` 和 Claude Code 的调用开关，再链接到仓库技能；技能的说明和参考文件仍只保存在仓库技能一处。入口缺失、过期或没有对应技能时治理检查失败；`--write` 只删除技能已不存在的生成入口，保留手写入口。

## 考虑过的替代方案

- **把 `.claude/skills` 做成指向 `../.agents/skills` 的符号链接**：不需要生成脚本，但不支持符号链接的 Windows 克隆会把它检出为一个小文本文件，Claude Code 随后找不到任何技能，也不报错。
- **把每个技能复制到 `.claude/skills`**：在所有平台可用，但每份说明和参考文件都多出一份需要保持一致的副本。
- **只依靠 Agent 指令中的链接**：只有一个位置，但技能描述始终进不了会话的技能列表。

## 后果

Claude Code 在所有平台列出全部仓库技能，每次调用多读一个文件后读取仓库技能。新增、改名或修改技能描述后需要重新生成入口，由治理检查强制执行。领域概念和术语表没有变化。

## 验证

[治理回归](../../../../arknights_mower/tests/verify_governance_tests.py)覆盖入口生成、指回技能的链接、过期与失去对应技能的入口、手写入口的保留，以及每个已提交入口与其技能一致。2026-12-02，一个正在运行的 Claude Code 桌面会话在入口生成后列出了全部十五个仓库技能；调用 mower-archive-agent-notes 时加载其入口，入口再指向仓库技能。其他 Claude Code 版本和平台未经观察。
