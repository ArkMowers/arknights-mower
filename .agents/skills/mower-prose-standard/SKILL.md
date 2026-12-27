---
name: mower-prose-standard
description: Use when writing or reviewing Arknights Mower formal prose, including documentation, skills, templates, PR or commit text, reports, comments, docstrings and UI copy. Preserve precise current facts; ordinary wording changes do not create records or glossary entries.
compatibility: Requires an Arknights Mower checkout and its repository contracts; this is a repository-local skill, not a standalone distribution.
---

# Mower Prose Standard

## Prose Review

Write for the intended reader. Keep the subject, action, object, conditions, exceptions and observable result clear. Preserve identifiers and use [the relevant document type](../mower-doc/references/doc-hierarchy.md#routing-rules) for definitions, behavior and procedures.

- Check affected terms against the [Arknights Mower Domain Glossary](../../../CONTEXT.md) ([中文](../../../CONTEXT.zh.md)). For other wording, use the relevant UI, code or documentation. Reuse verified sources. Ordinary wording changes require no glossary edit or decision record.
- On first mention, use the project document's approved name, purpose and relevant link. Use relative links in the repository and links to reviewed commits in published PRs.
- Label preserved quotations and counterexamples with their sources. Code formatting alone grants no exception. Apply the relevant [text checks](../../../scripts/README.md#formal-text-checks) and review meaning in context.

<a id="repository-vantage"></a>
## Repository Vantage

Can a reader verify the statement at HEAD without the writing session or review thread? Describe current behavior directly. Keep relevant history in decisions, postmortems, commits and PRs. For a dedicated audit of existing prose, use [mower-trim-cot-leakage](../mower-trim-cot-leakage/SKILL.md).

<a id="public-security-metadata"></a>
## Public Security Metadata

When the user or repository context marks a security issue as sensitive, embargoed or unsuitable for public disclosure, treat PR titles and bodies, Changelog entries, commit messages, branch names, review replies, CI annotations and public links as public metadata. Apply the disclosure boundary before selecting facts or drafting text.

1. Do not disclose the vulnerability class, severity, affected endpoint or sink when it identifies the weakness, attacker prerequisites, exploit chain, payload or proof of concept, secret values, or language confirming that a missing control existed. A user request to omit one sensitive issue from PR text also applies to the other public metadata for the same change unless the user explicitly sets a narrower boundary.
2. Use neutral but truthful wording about the maintained behavior, compatibility boundary or validation result. Do not claim that the change has no security impact or otherwise replace omitted facts with a false statement. Keep exact technical details in the implementation, focused tests and an authorized private disclosure channel; omission from public prose never authorizes weaker implementation or verification.
3. Before publishing, review the complete public metadata set for indirect disclosure through titles, examples, filenames, links or combined statements. Neutral metadata does not conceal the public Git diff. If publishing the requested branch, commit or PR would itself expose details outside the accepted disclosure boundary, stop and recommend a private security advisory or embargoed coordination instead.

<a id="chinese-prose"></a>
## 中文表达

沿用项目中的业务称呼，写清谁在什么条件下执行什么操作，结果怎样。说明设置时保留界面名称，交代设置控制的行为。涉及次数或等待时，说明每次做什么、何时继续、达到上限后怎样处理。

说明故障时区分现场观察、源码推断和未确认的原因。保留触发条件、实际后果和修复范围。删除不影响理解的细节，避免逐词翻译和堆叠名词。
