---
name: mower-ui
description: Use when designing, changing or reviewing Arknights Mower Web UI layout, visual surfaces, navigation shell, configuration pages or interaction details under ui/. Read only the reference for the affected surface; persisted state and device-selection rules stay in ui/AGENTS.md.
compatibility: Requires an Arknights Mower checkout and its repository contracts; this is a repository-local skill, not a standalone distribution.
---

# Mower UI

## Inputs and Output

Inputs: the requested UI change or review scope, the affected pages and components, and the governing sections of the [Web Access subsystem description](../../../docs/subsystems/web-access.md) or the [Desktop Window subsystem description](../../../docs/subsystems/desktop-window.md). Output: a change or review findings that keep the shared conventions below, with focused tests and visual inspection reported separately.

## Workflow

1. Identify the affected surfaces and read only the matching references:

   | Surface | Reference |
   | :--- | :--- |
   | Form rows, labels, menus, placeholders, item icons and avatars | [Layout and controls](references/layout-and-controls.md) |
   | Tips, floating surfaces, wheel scrolling and the watermark | [Surfaces and motion](references/surfaces-and-motion.md) |
   | Sidebar, title-bar menus, navigation entries and active highlights | [Navigation shell](references/navigation-shell.md) |
   | 任务配置, 设置, task editors and the running log page | [Configuration pages](references/configuration-pages.md) |

2. Read the subsystem section that the reference names before changing behavior. A reference records UI conventions and component ownership; the subsystem description owns user-visible behavior, and [ui/AGENTS.md](../../../ui/AGENTS.md) owns persisted state, device selection and build pitfalls.
3. Reuse the component, utility or style that the reference names before adding another. A convention that applies beyond one page goes into the matching reference in the same change; a page-specific detail stays in its component or subsystem section.
4. Verify with focused tests chosen through the [frontend development guide](../../../ui/README.md#修改入口与定向验证). For a visible change, also inspect the result in the running preview at the affected widths, and in both themes when colors or floating surfaces change. Tests alone do not establish layout or appearance.
5. In a review, report each deviation with the component, the convention it breaks and the visible effect.

## Completion

The change follows the references for every affected surface, reuses their shared components, and reports focused tests and visual inspection separately. Missing inspection stays explicit; a passing test suite does not stand in for it.
