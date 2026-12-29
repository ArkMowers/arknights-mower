---
format: decision
title: Running income simulations in a WebAssembly Worker
status: implemented
category: architecture
date: 2026-12-29
---

# Running income simulations in a WebAssembly Worker

## Problem

A long [income simulation](../../../../docs/subsystems/plan-editor.md#income-export) alternates between planning, observing rooms and settling production. Sending every intermediate arrangement across a language boundary would copy state at each decision. Returning all intervals as separate objects also increases peak memory.

## Decision

Run one complete simulation in a dedicated Worker. The editor owns validation, the input snapshot, the random seed and cancellation. Prefer the bundled WebAssembly module. Keep the existing Worker for explicit selection or initialization failure. Transfer numeric blocks and retain the same report interface for charts, exports and analysis.

## Alternatives considered

Parallelizing independent samples does little for a single long schedule. Replaying a fixed rotation for different seeds can miss inventory changes that trigger a backup plan. A server process would require a new transport and cancellation protocol.

## Consequences

The [session](../../../../ui/src/riic/incomeSession.js) retries once on initialization failure. A calculation error remains visible once simulation starts. Cancelling terminates the active Worker. New [saved results](../../../../ui/src/riic/incomeArchive.js) keep every sample interval and expand the data on demand. Changes to skills, scheduling or report fields require checking both implementations.

## Verification

The [production build check](../../../../ui/scripts/checkIncomeWasm.mjs) compared expected income and seeded order distributions for the same plan across both workers. [Session tests](../../../../ui/src/riic/incomeSession.test.js) covered cancellation and fallback. Offline browser checks exercised the timeline, export and reload after a 30-day warmup and 90-day sample. Blocking the module download preserved the seed in the legacy run. No game device was connected.
