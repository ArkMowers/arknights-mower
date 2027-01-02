---
format: decision
title: MuMu ad controls on Windows
status: proposed
category: feature
date: 2026-12-15
---

# MuMu ad controls on Windows

[中文](2026-12-15-mumu-ad-controls.zh.md)

## Problem

The [launcher check](../../../../docs/subsystems/device-control.md#15-game-foreground-observation) can dismiss a known Android popup before a game icon click. MuMu also displays startup images, fetches messages and sends usage reports on Windows. Its distribution channel can affect which promotions appear. These settings affect more than one emulator instance.

## Proposal

Offer these controls in the independent instance's connection settings and in the manager's 全局设置. Omit them from managed instance pages. Apply each confirmed change independently of batch configuration saves.

Keep [ordinary desktop launch permissions](../../../../docs/subsystems/software-update.md#14-windows-desktop-launch-permissions). The local user confirms each change separately. The startup cache belongs to the Windows account. All instances using one MuMu installation read the channel from its main configuration at startup. Record the original and selected channels beside that file so restoration preserves other installation settings. Neither task dispatch nor device discovery applies these settings.

Limit elevation to fixed hosts entries and one outbound firewall rule for the [MuMu updater](../../../../arknights_mower/utils/device/mumu_updates.py). Windows resolves the registered installation for both detection and creation. Removing the rule requires a matching local rule and leaves the hosts entries intact.

## Alternatives considered

Elevating the desktop would also grant its permissions to unrelated child processes. Changing the base disk would affect every instance using that image and require recovery after interrupted writes. Blocking server addresses can interrupt other services sharing those endpoints.

## Acceptance criteria

Exercise authentication, local access, channel conflicts, independent restoration of both hosts groups, firewall rule conflicts, cancellation and concurrent changes offline. On a disposable Windows installation compare update checks, instance startup, Game Center searches and local APK installation with and without the rule. Verify UAC approval and cancellation, restart behavior, the effect on ads and reporting, and recovery with another administrator's credentials.

## Risks

Domain overrides can affect updates and error reporting in other programs. The updater rule can prevent manual checks and security fixes. Show the affected names and consequences before confirmation. A channel change leaves the installed product intact. File checks cannot verify ad delivery or whether the client still sends reports.
