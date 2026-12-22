# Agent Workflow

## 1. Task Selection

Check the request and working tree. Preserve unrelated edits. Apply only the steps needed for the affected scope.

- **Read-only review** — Establish the comparison range. Report findings, evidence and uncertainty without changing files or record status.
- **Local repair** — Trace the entry point and callers. Check the governing contract and tests. Follow relevant decisions and known failures, using [proposals](notes/proposed/), [implemented decisions](notes/implemented/), [postmortems](../docs/postmortem/) or Git history when they help explain the behavior. Fix the actual path and verify the observable result. The change report or PR can carry the evidence.
- **Independent design decision** — Check [record ownership](notes/README.md#record-ownership) first. When a new boundary or guarantee needs its own rationale, prepare a bilingual proposal before implementation. Apply lifecycle changes only to that decision.
- **Documentation maintenance** — Edit the authoritative source, preserve valid metadata and repair affected links. Documentation alone requires no new decision, invariant or runtime test.

## 2. Authority and Record Ownership

Use the [Arknights Mower Coding Standards](../CODING_STANDARDS.md) for shared guarantees and [documentation routing](skills/mower-doc/references/doc-hierarchy.md#routing-rules) to locate detailed rules. Extend an existing guarantee where it covers the change. Give new guarantees meaningful names, direct contract links and focused tests.

Search proposed and implemented decisions before creating a record. Update an existing decision when its rationale, references or evidence change. Follow the [Arknights Mower Decision Record Guide](notes/README.md) for formats, historical identifiers and lifecycle criteria.

Apply [Concept Impact Review](../CODING_STANDARDS.md#concept-impact-review) when domain concepts are affected. Unchanged definitions need no glossary edit. Changes require [explicit user approval](../AGENTS.md#4-global-execution-constraints).

## 3. Skill Selection

Choose by task. Reuse work across skills and read references on demand.

- Review and design — [code review](skills/mower-code-review/SKILL.md), [simplification](skills/mower-find-simplifications/SKILL.md), [guarantees and tests](skills/mower-define-invariant/SKILL.md), [retrospective](skills/mower-retro/SKILL.md).
- Implementation — [authentication for remotely callable interfaces](skills/mower-api-auth/SKILL.md), [UI](skills/mower-ui/SKILL.md), [game version updates](skills/mower-version-update/SKILL.md).
- [RIIC](skills/mower-riic/SKILL.md) — Base knowledge, read-only plan checks, income simulation and image exchange. For [run-order diagnosis](skills/mower-riic/references/run-order.md), distinguish the order collected from the one starting production.
- Documentation — [placement](skills/mower-doc/SKILL.md), [record transitions and pruning](skills/mower-archive-agent-notes/SKILL.md), [prose](skills/mower-prose-standard/SKILL.md), [audit of existing text](skills/mower-trim-cot-leakage/SKILL.md).
- Delivery — [commits and merges](skills/mower-commit/SKILL.md), [outgoing checks](skills/mower-pre-push-checks/SKILL.md), [PR text](skills/mower-pr/SKILL.md).

Keep instructions within the [size budgets](../scripts/instruction_budgets.json). Move specialized detail to on-demand references. Regenerate Claude Code entries after adding, renaming or changing the description of a skill.

## 4. Verification and Reporting

Use the [check selection table](skills/mower-pre-push-checks/SKILL.md#2-select-checks-by-surface) for commands, including document checks and skill generation. Apply the [verification rules](../CODING_STANDARDS.md#5-verification-discipline) to actual callers. Distinguish observed behavior, structural checks and review conclusions. Report relevant failures and unverified behavior.

- **File or data migration** — Check readers, writers, generators, archive names, packaging and OTA starting files. Verify installation from the real package layout with shipped files and platform text conversions.
- **Policy or default change** — Compare runtime behavior, UI, help, FAQ and the contract on each affected platform. Verify saved choices and independent settings.
- **Review feedback** — Check claims against the code and contract. Explain the impact and evidence. For authorized repairs, verify the failing case before and after the fix when practical. Check delegated changes in the resulting tree.
- **PR updates** — When asked to reply to reviews, answer in the original thread with the commit, check results and disposition. After changing the head, recheck unresolved threads, approval and required CI results. Merge only with authorization and successful required checks on that head.
