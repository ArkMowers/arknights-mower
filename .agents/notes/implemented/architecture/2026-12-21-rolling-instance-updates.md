---
format: decision
title: Rolling desktop instance updates
status: implemented
category: architecture
date: 2026-12-21
---

# Rolling desktop instance updates

## Problem

Instances share an installation. Waiting for a trade order can leave another instance offline through its next appointment. Replacing files under a running order can mix code and dependencies from two versions.

## Decision

The [installer](../../../../arknights_mower/utils/software_update_worker.py) starts replacements from one prepared copy during a [rolling update](../../../../docs/subsystems/software-update.md#active-trade-orders-during-manual-installation). Each instance releases its configuration space before its replacement starts. The two versions share update coordination and use separate OCR services. Only replacements belonging to the current rolling job can resume tasks during installation. The installer switches the shared installation after the old processes exit.

## Alternatives considered

Waiting with all instances running protects current orders but delays every restart. Restarting early instances a second time from the final installation interrupts their resumed tasks.

## Consequences

Instances can resume independently without a second restart. The running copy and any separate dependency environment consume disk space until a later verified update can retire them. Targets without the protocol require a coordinated restart. If installation fails, rollback must release the replacements before restoring the original instances.

## Verification

The [source transaction tests](../../../../arknights_mower/tests/software_update_transaction_tests.py) passed with three local processes and simulated order states. They verified independent restarts with changed and unchanged dependencies, retained process identities and recovery after an installation failure. The tests did not run a game client or a packaged desktop release.
