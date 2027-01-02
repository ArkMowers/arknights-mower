---
format: decision
title: Local control of desktop Web UI listeners
status: implemented
category: architecture
date: 2026-12-31
---

# Local control of desktop Web UI listeners

## Problem

The [desktop launcher](../../../../webview_ui.py) previously opened every IPv4 interface when a user set a Token, even for an outbound relay. The [Web Access contract](../../../../docs/subsystems/web-access.md#1-session-boundary) also permits authenticated relay users to change a standalone instance's Token. The host operator needs independent control over incoming connections.

## Decision

Each instance can restrict the default listener through a [local address file](../../../../docs/subsystems/web-access.md#desktop-web-listeners). With a configured Token, an absent file retains the all-interface default for existing direct clients. An empty file restricts access to loopback so truncating the file during an edit cannot widen access. Keeping the file outside the Web UI configuration model and [archive transfers](../../../../docs/subsystems/config-backup.md#1-scope) preserves the restriction across remote edits and restores. The update worker reuses the actual binding during handoff.

## Alternatives considered

Defaulting to loopback for all installations would disconnect existing remote users on upgrade. Putting the address beside the Token would let a remote edit remove a local restriction. An environment variable inherited by the manager would give its children the same setting. Binding only a selected LAN address would break the local window and supervisor probe.

## Consequences

For relay-only access, the operator must [select loopback locally](../../../../README.md#桌面版的直连地址). Removing the file restores the token-dependent default. Anyone with write access to the instance directory can change the next launch's binding. If an adapter disconnects, keeping the local listener avoids repeated supervisor restarts.

## Verification

Offline checks covered [launch and fallback](../../../../arknights_mower/tests/desktop_lifecycle_tests.py), [manager admission](../../../../arknights_mower/tests/manager_instance_controls_tests.py), [remote configuration](../../../../arknights_mower/tests/standalone_web_access_tests.py) and [archive restoration](../../../../arknights_mower/tests/config_backup_tests.py). Two loopback addresses on Windows exercised authentication, update handoff and port release. External networks were outside this check.
