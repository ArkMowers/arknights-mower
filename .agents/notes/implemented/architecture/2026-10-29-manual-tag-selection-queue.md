---
format: decision
title: Manual Rare-Tag Selection Through a Persisted Workflow Queue
status: implemented
category: architecture
date: 2026-10-29
---

# Manual Rare-Tag Selection Through a Persisted Workflow Queue

## Problem

The selection policy leaves six-star, support-robot and configured five-star tag groups for the user. Before this decision, the solver sent the rare-tag notification, advanced the slot and returned without selecting tags; the user had to finish the recruitment in the game or lose the observed opportunity. The solver runs as one bounded scheduling step with no user interaction channel, so an in-run wait would block other scheduled work, survive no restart and still require an external way to receive the choice.

The [Arknights Mower Recruitment subsystem description](../../../../docs/subsystems/recruitment.md#manual-tag-selection) defines the manual selection rules. Under the [manual selection authority](../../archived/simplification/2026-10-11-recruit-manual-selection.md), manual five-star groups require a user choice. The workflow queue stores the choice for a later recruitment run.

## Decision

Record the pending tag snapshot in the instance database and execute the user's later choice in a subsequent recruitment run. [`RecruitmentRecorder`](../../../../arknights_mower/utils/recruitment_record.py) owns the evidence. [`recruitment_manual.py`](../../../../arknights_mower/utils/recruitment_manual.py) manages the workflow queue. [`RecruitSolver`](../../../../arknights_mower/solvers/recruit.py) stores the five observed tags, calculated combinations with their minimum-rarity candidates, its own preferred combination and the policy reason before it skips the slot.

The user chooses one to three tags in the recruitment page and submits them through [`manual.js`](../../../../ui/src/recruitment/manual.js) and the [`/recruitment/manual`](../../../../arknights_mower/views/recruitment.py) endpoints. The choice is stored as queued together with its account binding; each slot keeps at most one active choice, and a new tag group for the same slot replaces the earlier one as stale. A later recruitment run re-reads the tag page and applies the choice only when the freshly recognized five-tag set equals the stored set; it then uses the existing tag selection, duration and start path. A changed group, occupied slot or changed account binding invalidates the choice. The command returns an explicit scheduled status, and a missing permit keeps the row queued with a detail.

When the full selection has no exact stored combination, Mower uses the highest guarantee among matching subsets and keeps all selected tags for the game action. This covers selecting Top Operator together with Senior Operator. A calculator choice includes its duration. If the same tags also allow a support robot, the selected duration determines which candidates and minimum rarity apply.

Mower schedules a due `recruit_actions` task for the submitted slots or reuses a dispatchable task of that kind. Startup restores queued requests. A withdrawal leaves unrelated slots untouched. After verifying the screen, the solver checks and claims the queued choice in one transaction. A withdrawal or edit that commits first prevents the click. Once claimed, the choice stays fixed until the solver finishes checking the start. This keeps the recorded tags and permit count consistent with the game action. It never waits for user input. The queue records user requests. The existing append-only events record observed starts and results.

## Alternatives considered

- Wait inside the solver for a user response: gives immediate handling but blocks the scheduling step, does not survive a restart, needs an interactive channel and conflicts with the rule that runtime results do not add waits.
- Reply through the rare-tag notification or a free-text configuration value: no structured validation, no per-slot or per-group identity, and no account boundary.
- Select the solver's preferred combination automatically: removes the user's authority over the rare choice, which is the reason the group was left untouched.
- Upload the group to an external service and let a remote choice return: adds a network dependency and a data-export boundary that the feature does not require.

## Consequences

The user can finish rare tags from the page without returning to the game, and the choice survives Mower being stopped. The cost is that execution waits for a recruitment run and the observed tags can become invalid in the meantime; the UI reports awaiting, queued, applied and stale states instead of promising a start. Tag recognition accuracy bounds the exact-set association, and the account binding is a user declaration rather than verified game identity.

The stored combination table is not a complete recruitment history and does not establish actual tag-drop probabilities. The UI labels guarantees as conditional except for nine-hour senior and top-operator tags. A future interactive channel or a live device session could reduce the execution delay, but only with a different scheduling boundary and explicit recovery guarantees.

## Verification

[Manual storage tests](../../../../arknights_mower/tests/recruitment_manual_tests.py) cover active deduplication, binding isolation, validation, idempotency, cancellation and status conflicts. [Manual solver tests](../../../../arknights_mower/tests/recruitment_manual_solver_tests.py) exercise the production solver with device input replaced: matching tags prepare and start the stored selection; changed tags or an occupied slot become stale; a missing permit keeps the row queued; a three-star manual choice is not refreshed; save and read failures do not change the original workflow; the notification is sent once per active group. The extended [route tests](../../../../arknights_mower/tests/recruitment_route_tests.py) cover the token boundary, request validation, 404 and 409 mapping, scheduling without duplicate tasks and backward event pagination.

[Page tests](../../../../ui/src/pages/RecruitmentStats.test.js), [manual-panel tests](../../../../ui/src/recruitment/RecruitManualPanel.test.js) and [manual-loader tests](../../../../ui/src/recruitment/manual.test.js) cover submission, cancellation, waiting states, combination matching and failed requests. These are offline checks; they do not establish recognition accuracy on unseen frames, actual game completion or user behavior on a live device.
