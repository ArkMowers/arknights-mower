---
format: decision
title: Pruning Active Decision Records and Freezing the Archive
status: implemented
category: process
date: 2026-12-02
---

# Pruning Active Decision Records and Freezing the Archive

## Problem

Every repair searches active decision records before editing. On 2026-12-02 the implemented tree held 284 records, 278 of them written in September and October 2026 under an earlier workflow. Many restated rules that subsystem descriptions now own, and some still described one-minute continuations that [Deferral Evidence](../../../../docs/subsystems/base-scheduler.md#deferral-evidence) rejects. The lifecycle rules allowed archiving but gave no deletion criterion or calibrated examples, so the backlog stayed active and each search returned it in two languages. Archived records could also be edited to repair links, so historical text drifted from what was decided.

## Decision

[Pruning](../../README.md#pruning-the-active-corpus) classifies records by future decision value. Small UI, log-level, wording and mechanical records are deleted with their inbound links repaired; records whose reasons still guide changes stay active; completed decisions with only historical value are archived. A new record checks the records it may supersede in the same change. [mower-archive-agent-notes](../../../skills/mower-archive-agent-notes/SKILL.md) holds the audit workflow and calibrated examples.

Archived records are frozen after their archival change. The governance link and Avoid-term checks skip them, and [verify_agent_instructions.py](../../../../scripts/verify_agent_instructions.py) rejects an in-place edit. The same check lists a record whose English or Chinese file changed without the other.

The first audit covered all 284 implemented records. Of the 51 that no current document linked to, 6 were deleted, 24 archived and 21 kept; of the 233 that subsystem descriptions linked to, 9 were deleted, 89 archived and 135 kept. A record stays active when the sentence linking it says that it defines or specifies a rule. Links to archived records point to their new location and describe them as records of defect history or verification.

## Alternatives considered

- **A hash manifest sealing every archived record** also detects edits that bypass the comparison base, but with 135 archived records a comparison of the Git change set catches in-place edits without a second file to maintain on every archival.
- **Archiving by age or length** is simple to apply, but it would archive short records that still state an ownership boundary or a reintroduction risk, as the calibrated examples show.
- **Keeping every implemented record active** loses nothing in place, but keeps stale guidance such as fixed one-minute continuations in the inventory that repairs consult.

## Consequences

Searches return fewer records, and the active ones are more likely to be current. Deleted records remain readable only in Git history, so deletion is limited to records without reasons worth reading again. Most legacy records were classified from their summaries, sections and linking sentences rather than a full reread; a later change that touches a kept record can still archive it under the same criteria. Domain concepts and the glossary are unchanged.

## Verification

The [governance regressions](../../../../arknights_mower/tests/verify_governance_tests.py) cover skipped archived links and Avoid terms, rejection of an in-place archive edit, single-language change reports and the quick scan scope. The governance check passed on the audited tree; it does not establish whether each audit outcome was the right one, which rests on the classification against the pruning criteria.
