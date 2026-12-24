---
name: mower-ui
description: Use when designing, changing or reviewing Arknights Mower Web UI layout, visual surfaces, navigation shell, configuration pages or interaction details under ui/. Read only the reference for the affected surface; persisted state and device-selection rules stay in ui/AGENTS.md.
compatibility: Requires an Arknights Mower checkout and its repository contracts; this is a repository-local skill, not a standalone distribution.
---

# Mower UI

## Design for the next action

A Mower session can run for hours while the user looks in for a few seconds. The first view should answer what is running, what needs attention and what the user can do here. Keep the active instance, range or plan beside the answer.

Choose the composition from what the user needs to recognize, compare or change. [运行](../../../ui/src/configuration/sections/RunSection.vue) connects the start, interval and idle action in execution order. [养成规划](../../../ui/src/growth/GrowthOverview.vue) pairs the training queue with material readiness. [仓库](../../../ui/src/pages/depot.vue) leads with a total and aligns the items that contribute to it. Keep detail where it identifies an operator, a material or a change of state.

- **Lead with the work.** Give the current task one clear focal point. Show a failure or handoff beside it even if the affected record falls outside the visible queue. Keep routine history in order. Opening a warning should reach the record that explains it.
- **Name the scope of a number.** Keep a per-object cost with its object. Give a shared budget its own label and a path back to the items that consume it. A rate needs a named outcome and a source. An unknown value and a confirmed zero call for different actions.
- **Place each component in context.** Identify what the parent already groups and what the neighbours compete for. Use spacing, alignment and type to connect related parts. Keep an operator’s name and state beside the portrait. Place a material’s name and quantity beside its icon. Keep comparison columns and hit areas predictable.
- **Give each boundary a job.** Align readings that belong together. Use a shared surface for related edits or a single chart with its controls. Give independent items a visible edge when it helps users distinguish targets. A field shows what can change before hover. Adding a dependent row should keep the group and its initiating control recognizable.
- **Reveal detail where the user acts.** Keep the frequent action, its cost and any unmet prerequisite visible. Put diagnostics, long rules and infrequent settings one step away. After inspection, restore the selected object, focus and reading position.

## Choose a starting point

Use the relevant row and follow only the references needed for the change.

| User task | Start here | Design choice |
| --- | --- | --- |
| Read a report or browse a list | [Page layout and controls](references/layout-and-controls.md#page-layout) | Put the question the report answers first. Keep filters with the results they affect and let a selection reveal detail. |
| Change a task or setting | [Configuration pages](references/configuration-pages.md) | Show the current choice, its effect and any missing prerequisite together. |
| Monitor ongoing work | [Running log](references/configuration-pages.md#running-log-page) | Keep the current state and stop control reachable as history grows. |
| Edit a plan or work in several views | [Workspaces](references/layout-and-controls.md#workspaces) | Choose where the work belongs by what the user needs to compare and where they will return. See [object details](references/layout-and-controls.md#object-details). |
| Add a destination or change window controls | [Navigation shell](references/navigation-shell.md) | Establish how to enter, identify and return to the page on desktop and mobile. |
| Style a component or add feedback | [Surfaces and motion](references/surfaces-and-motion.md) | Use the shared theme for the element's role and show what changed in place. |

Use the shared component first. A local variation should solve a specific problem, such as keeping a market chart and its time controls visible together. Explain that tradeoff in the review and compare it with the shared default at the affected widths.

Keep reusable design choices in these references. The [Arknights Mower Web Access subsystem description](../../../docs/subsystems/web-access.md#6-frontend-navigation) and the relevant feature description define observable behavior. [UI state rules](../../../ui/AGENTS.md) cover persistence, device selection and build pitfalls.

## Review the result

Choose [focused tests](../../../ui/README.md#修改入口与定向验证) for the changed behavior. For visible changes, use the [offline preview](../../../ui/README.md#使用示例数据预览) to perform the affected operation and inspect these cases where they apply.

| Check | Look for |
| --- | --- |
| First view and return | Identify the active scope, state and next action without opening help. Open a specific item from a filtered list, edit it and return. Check the exact target, filter, selection, draft, focus and reading position. Repeat with an edit that removes the opener. |
| Width and content | Compare browser screenshots of an empty, short and long list. Try a long Chinese label and a short window. Narrow the window and widen it again during an edit. After each layout change, check the selected object, draft, focus and reading position. Compare the alignment of adjacent values when only one has an icon, error or second line. Check which region scrolls. |
| Input | With the pointer away, distinguish readouts, actions and fields. Use the keyboard to open, change and dismiss a control. Check focus after a delayed save and after leaving during that save. Confirm touch users can find the same actions. |
| Response | Repeat a quick action, interrupt it and return to the view. Watch for a late result, a moving target or an extra request. Check reduced motion. |
| Data and appearance | Distinguish loading, no results, failure and successful data. Check both themes for changes to color or floating surfaces. Inspect a menu over real content. |

Report tested behavior and visual observations separately. Name the page, width, theme, state and any uninspected case that matters. For a finding, identify the component, the relevant convention and the effect on the user's task.
