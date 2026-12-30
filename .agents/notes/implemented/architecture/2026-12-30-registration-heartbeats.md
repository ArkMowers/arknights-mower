---
format: decision
title: Windows Registration Heartbeats
status: implemented
category: architecture
date: 2026-12-30
---

# Windows Registration Heartbeats

[中文](2026-12-30-registration-heartbeats.zh.md)

## Problem

Previously [RuntimeRegistration](../../../../arknights_mower/utils/update_runtime.py) synced and replaced one JSON file every second per process even when only the observation time changed. [Automatic updates](../../../../docs/subsystems/software-update.md#idle-only-automatic-updates) require a recent idle observation from each ready instance.

## Decision

The [registration file](../../../../docs/subsystems/software-update.md#4-registration-scan-boundary) remains the durable process snapshot. On Windows, ready instances, managers and shared OCR processes publish unchanged observations through a session-local mapping. The complete saved record determines the mapping name so a timestamp cannot be transferred between different states. Scans verify process identity before using that timestamp. Other platforms retain file publication.

## Alternatives considered

A longer heartbeat interval risks rejecting idle instances. Removing file sync weakens recovery after a failed state change. Reusing one shared timestamp across snapshots could renew a stale idle verdict after the instance becomes busy.

## Consequences

Each unchanged tick reads a small file and updates two copies of the timestamp in memory. State changes and explicit publications retain synchronized file replacement. Readers outside the session and older readers may see an older timestamp and defer automatic installation. A failed change cannot renew the previous observation.

## Verification

[Offline Windows tests](../../../../arknights_mower/tests/update_runtime_tests.py) verified 300 unchanged ticks without a file replacement, a second process reading the latest observation, expiry, interrupted writes, missing files, mapping failure and cleanup. A separate replay with a simulated clock measured one file sync across 600 idle observations, down from 600. These counts measure registration operations only.
