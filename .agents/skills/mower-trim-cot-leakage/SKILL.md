---
name: mower-trim-cot-leakage
description: Use when auditing or repairing Arknights Mower text that reads like a leaked reasoning transcript — references only the authoring session, drafts or review thread can resolve, change narration on current-state surfaces, review choreography, reviewer-addressed justification, control-flow narration or hedged planning residue — in comments, docstrings, documentation, skills, UI copy or active decision records. Not for choosing which facts a PR body or commit message reports.
compatibility: Requires an Arknights Mower checkout and its repository contracts; this is a repository-local skill, not a standalone distribution.
---

# Mower Trim Chain-of-Thought Leakage

Chain-of-thought leakage (思维链泄露) is text whose vantage is the authoring session rather than the repository: it cites what only that session could see, narrates the change instead of stating the result, or argues with a reviewer who is no longer present. The [repository vantage rule](../mower-prose-standard/SKILL.md#repository-vantage) in the prose standard defines the test; this skill audits existing text against it and repairs what it finds.

## Inputs and Output

Inputs: an explicit scope (files, directories or a diff) and, for repairs, authorization to edit it. Output: findings with location, class and proposed restatement, or the repaired text with the checks run. A clean audit is a valid result.

## The Test

For each suspect passage ask: can a reader at HEAD, without the session transcript, drafts, PR thread or review discussion, resolve every reference and verify every claim? If not, restate the surviving facts from the repository's vantage and delete the rest. If so, the passage is not leakage, however historical it sounds; a resolvable change story on a current-state surface is still change narration (class 3).

## Classes

1. **Session-only citations**: `(decision 3)`, 方案 B, plan step numbers, audit item codes, "the draft", 上一稿, "as discussed above". Cite the committed owner by name and link, or restate its fact so it stands alone.
2. **PR or commit vantage on current-state surfaces**: "this PR adds", "a later PR", 本次改动, 这次修复, "the previous commit". State the mechanism or the current limit; work that remains goes to the owning record or the change report.
3. **Change narration**: "used to", "no longer", "now" contrasting with a past state, "the old X", 原来, 不再, 改为, 新版. State present behavior; a repaired defect becomes a present-tense counterfactual ("without X, Y happens"), never repository history.
4. **Review choreography**: "the review round tightens", "rejected in review", "as the reviewer asked", two-axis review, 按评审意见, 本轮, 第二轮. Keep the decision and its reason as plain fact; drop who said it and when.
5. **Reviewer-addressed justification**: comments such as "this cast is safe because…" or "这样写没问题，因为…". State the invariant that makes the code correct, or delete the comment when the code shows it.
6. **Restatement transcripts**: control-flow narration ("first we…, then…", 先……再……), test walkthroughs and proofs of obvious branches. Delete them; keep non-obvious obligations, timing, ownership and failure behavior.
7. **Hedges and planning residue**: "probably fine for now", "should be enough", 暂时, 先这样. State the actual bound or the known gap and where it is tracked.
8. **Working-language slips**: stray working notes in the other language. Mower quotes UI labels, game names and preserved sources in their original language on purpose; those stay.

## What Stays

- Runtime old and new states: "a saved name that no longer matches is not a binding", "previously opened cards", 旧连接释放后. These describe lifecycle, not repository history.
- Compatibility facts that name legacy data or formats, such as migration of an old file or how older senders are read.
- Genre sections of decision records: historical observations in Problem, real alternatives, and Verification that names checks actually run and observations not made. Session vantage words inside them still go: "本轮没有新增真实设备观察" becomes "实施时没有真实设备观察" or names the dated record.
- Postmortem timelines, measured values with their evidence ("measured: 512 nests ≈ 0.15 s"), counterfactual regression notes and suppression reasons.
- Preserved quotations and counterexamples registered in [prose_sources.json](../../../scripts/prose_sources.json), and evaluation fixtures.
- PR bodies and commit messages describe a change by genre; [mower-pr](../mower-pr/SKILL.md) and [mower-commit](../mower-commit/SKILL.md) decide which process facts they report. This skill removes only classes 1, 4 and 5 there.

## Workflow

1. Confirm the scope. Exclude [archived decision records](../../notes/archived/AGENTS.md), which are frozen, together with vendored and generated files; repair a generated file through its source.
2. Audit read-only first. Run the [recall probes](references/recall-probes.md) over the scope and judge every hit against the test and the stay list. The probes miss cases, so also read the densest prose in scope without them: module docstrings, subsystem sections, skills and active records.
3. Before deleting, list the passage's propositions and restate each fact that must survive. Avoid overcorrection: do not turn an obligation into a suggestion, present a hypothetical as shipped behavior, drop the evidence source or delete a true fact.
4. Repair at the owner. Edit the authoritative source rather than a copy; change both languages of a bilingual record in the same edit; regenerate generated files from their source. UI copy and log messages are user-visible: change them only together with the tests that assert them.
5. Verify. Rerun the probes, expecting only stay-list hits; run `python scripts/verify_governance.py --quick --base <comparison-commit>` and the focused tests that assert any changed string.

## Completion

Every finding names its location, class and restatement, or the repair is applied with its checks reported. Remaining hits are on the stay list, and no fact that held at HEAD was lost.
