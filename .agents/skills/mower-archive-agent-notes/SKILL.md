---
name: mower-archive-agent-notes
description: Use when an Arknights Mower decision actually changes between proposed, implemented, archived or rejected, or when auditing active decision records to delete, archive or keep them by future decision value. Do not run for routine review fixes, same-state document merges or cleanup of uncommitted duplicate records.
compatibility: Requires an Arknights Mower checkout and its repository contracts; this is a repository-local skill, not a standalone distribution.
---

# Mower Agent Note Lifecycle

## Inputs and Output

Inputs: the selected record or audit scope, the target state and evidence for it. Output: transitioned or deleted records with aligned status, preserved references and working links; an audit also reports every outcome.

## Transition

1. Apply [record ownership](../../notes/AGENTS.md#1-record-ownership). A same-topic repair or merge that leaves the decision active updates its record in place. Uncommitted duplication can be cleaned up without manufacturing an archived decision.
2. Verify the [target-state criteria](../../notes/AGENTS.md#2-lifecycle-taxonomy). For implementation, inspect the actual code, relevant behavior results and review findings; neither Git commit status nor a referenced file's existence proves implementation.
3. Run the [transition script](scripts/archive_note.py) only for the justified state change:

   ```bash
   python .agents/skills/mower-archive-agent-notes/scripts/archive_note.py <note-path> --to <state>
   ```

   The script moves the English and Chinese files carrying `format: decision`. Legacy records without that marker retain their three-file transition, including the sidecar. A decision marker with a sidecar is rejected; it cannot bypass legacy metadata checks. The script updates status, but does not run tests, establish approval or certify the semantic criteria. Moves are sequential and are not transactional; inspect files before retrying an interrupted transition.
4. Update affected links in active text. An archived decision may receive a link to its replacing decision in the archival change; afterwards it is [frozen](../../notes/archived/AGENTS.md). Rejected proposals retain their rationale. Run `python scripts/verify_governance.py --quick --base <comparison-commit>` and report its structural results separately from the state decision.

## Audit and Prune

1. Read [pruning](../../notes/README.md#pruning-the-active-corpus) and select the scope: a category, a date range or the records that a new decision may supersede. A new record always triggers this check for the decision it covers.
2. For each record, establish what owns its facts now: the subsystem description, code, tests and newer records. Find inbound links with `rg <slug>`. Read the sentence that links it: when a subsystem description says the record defines or specifies a rule, keep the record active unless that rule moves into the description in the same change; a sentence that cites it for defect history or verification allows archiving, and then says that the record records that history.
3. Classify by future decision value against the calibrated examples below. Length and age help find candidates but never decide the outcome; apply one outcome to analogous records.
4. Delete a record with all of its files and repair or remove inbound links; archive through the transition script; leave kept records unchanged.
5. Report the records kept, deleted, archived and rejected per category, each borderline outcome with its reason, and the scope left unaudited.

## Calibrated Examples

These examples set the bar; the word counts show that size is not the test.

Deleted:

- Cache save log visibility, 78 words: a successful save moved to DEBUG; the logging rules and handler levels carry the fact.
- Resource migration test boundary, 78 words, and cross-dormitory priority regressions, 147 words: test-only changes whose assertions live in their suites.
- Shared device detection startup, 100 words: one UI request path reused, behavior unchanged.
- Shared plan group colors, 58 words: the plan editor description already stated the shared color map, so its delegating sentence was removed with the record.

Archived:

- The early intelligent rescue records, such as rescue dormitory execution (154 words) and rescue worker rotation and retry (274 words): the [base scheduling description](../../../docs/subsystems/base-scheduler.md) now owns their rules, and their one-minute continuations contradict current [Deferral Evidence](../../../docs/subsystems/base-scheduler.md#deferral-evidence). They are history, not guidance.
- Configurable group recovery spread, 166 words: the setting and its bounds are in the base scheduling description, and the record adds no further rationale.
- Session review repairs, 304 words: the device and scheduling descriptions cite it only for its offline regression cases.

Kept:

- Reduced motion for Drawer and Tooltip, 301 words: a small UI change whose record explains why the overrides need `!important` and a parent selector, which matters to anyone removing them.
- vicons ES module imports, 375 words: the reason behind the import restriction and the risk of reintroducing CommonJS icons.
- Screenshot archive deletion ownership, 130 words: an ownership boundary between `ScreenshotStore` and `ScreenshotCleanup`.
- Daily completion status, 1218 words: a recent architecture decision with real alternatives.
- Fiammetta recovery position, 238 words: a short rescue record kept because the base scheduling description says it defines that exception.

## Completion

The selected transition or audit outcome is supported by evidence, both language files and any legacy sidecar agree on state, links and references are reviewed, and unaudited scope is stated. Unchanged state completes the assessment without invoking the script.
