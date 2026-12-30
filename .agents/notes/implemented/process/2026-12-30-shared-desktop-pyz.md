---
format: decision
title: A shared Python archive for the desktop launchers
status: implemented
category: process
date: 2026-12-30
---

# A shared Python archive for the desktop launchers

## Problem

The two Windows executables in the alpha.17 release each contain 13.37 MiB of identical compressed Python modules. Users must still be able to launch either program and [run a detached update](../../../../arknights_mower/utils/software_update.py) with just that executable and the internal directory.

## Decision

[The desktop builds](../../../../build_assets.py) collect the union of both dependency lists in `_internal/mower.pyz`. Mower's source tree stays separate. Each executable keeps its own entry script and an empty PYZ for the bootloader. [A short script](../../../../scripts/mower_archive.py) selects the external archive before PyInstaller installs its importer.

## Alternatives considered

PyInstaller's MERGE handles binaries and data, leaving both module archives intact. Forwarding one launcher to the other would change which process owns the window. Embedding the archive in one executable would require copying both launchers to the standalone updater.

## Consequences

The OTA publisher replaces the entire shared archive when its contents change. Shipping `server.py` and `webview_ui.py` as source keeps edits to these modules out of the dependency archive when the import graph stays the same.

The launchers share one copy of the dependencies and can still run separately with the runtime directory. A missing archive affects both. The handoff relies on the bootstrap order and private archive path in PyInstaller. When updating PyInstaller, check the [release packages](../../../../doc/release-platforms.md) by running each launcher with its runtime and without its sibling.
