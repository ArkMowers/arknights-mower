# Layout and Controls

## Page layout

For a report, list or resource page, start with [PageLayout](../../../../ui/src/components/PageLayout.vue) and put [PageHeader](../../../../ui/src/components/PageHeader.vue) in its `header` slot. [森空岛签到统计](../../../../ui/src/pages/SklandStats.vue) pairs a short title with one refresh action. [基建报表](../../../../ui/src/pages/report.vue) shows how a range selector, display mode and report actions share the header.

| Decision | Default | Adapt when |
| --- | --- | --- |
| Reading width | Let `PageLayout` center the content. Its `max-width` prop sets the reading width. | Columns that users compare side by side need more room. Change the prop before adding a wrapper. |
| Hierarchy | Use one title. Put the scope, update time or data source in `#context` so it stays outside the heading. Inherit body type. | For a changing value, use tabular numerals and keep the unit next to the value. Label counts by what they measure, such as plan entries or material types. |
| Actions | Place page actions in `#actions` and row actions beside their object. Emphasize the next action within each group. Keep refresh and help quiet. | A filter changes just one chart. Put it in that chart's heading so its scope is clear. |
| Narrow widths | Keep short actions on the title row while they fit. Let the group move below the title and wrap its own controls as space runs out. | Preserve the axis the user compares. If groups of columns answer different questions, let users switch groups while keeping row labels and filters. Scroll a wide table locally when comparison needs both axes. |

### Grouping and comparison

Use the [type and spacing scale](../../../../ui/src/styles/breakpoints.css) to make relationships visible. Pick an edge for repeated readings. Let the focal object break that alignment when it helps identification. Keep each label closer to its value than to the next object.

| Relationship | Starting point |
| --- | --- |
| An icon, value or unit and its label | `--spacing-xs` (4px) or `--spacing-sm` (8px). Keep the unit with the value. Use `--caption-size` for a short note. |
| Rows under a shared heading | Use `--section-title-size` and a 12–16px gap to the rows. Align repeated values with tabular numerals. Add a divider where the subject changes. |
| Sections on an open page | `PageLayout spacious` gives sections 16–24px of separation and the page 16–32px of padding. A page of padded panels uses the default spacing. |
| Readings under one filter | [MetricSummary](../../../../ui/src/components/MetricSummary.vue) pairs labels and values in one responsive list. Use `compact` for a secondary group of short counts. Keep an unknown value distinct from zero. |

When users compare many objects, align the values they scan. A long name, missing change or optional action can shift a total out of line. Reserve space for the varying part across a row or align the totals at the bottom. Keep separate actions such as inspect and favorite independently focusable.

Cards help people recognize an image. A table helps them compare several numbers down a column. If both views serve the same collection, derive them from the same filtered data. Switching presentation should retain the query, selection and scope of each value.

| Task | Relationship to preserve |
| --- | --- |
| [Prepare materials](../../../../ui/src/growth/GrowthMaterialsView.vue) | Keep the material name, icon, stock and required amount together. Wrap each label and number as a unit. |
| [Compare inventory](../../../../ui/src/pages/depot.vue) | Keep the item name legible above the total. Align totals even when only some items have a signed change or trend. Give the detail and favorite actions separate targets. |
| [Inspect rewards](../../../../ui/src/skland/SklandRewardReport.vue) | Link a reward and its count to the days it appeared. When date labels crowd together, show fewer ticks and preserve each day’s position. Check the longest total at high zoom. |
| [Review collections](../../../../ui/src/pages/RecyclingStats.vue) | One period applies to all readings. A retry belongs to the affected collection. Update that row in place. |

## Workspaces

Choose one vertical scroll owner. Keep the default page scroll for reports and lists. Use `parent-scroll` when the shell controls scrolling. Keep a sticky toolbar and its filter popup attached to the same scroll container.

Use `fill` for a workspace with its own toolbar and scrollable pane. This removes the standard header and outer padding. In [stock mode](../../../../docs/subsystems/web-access.md#base-report-page), the quote area scrolls while the time controls stay visible.

Give each view a distinct task. Use [WorkspaceViewNav](../../../../ui/src/components/WorkspaceViewNav.vue) for peer views. Match `panelId` to the tab panel and label it from the selected tab. Keep navigation in place when the selection changes. Put filters above the subset they affect.

Decide what needs to stay visible during the next action. A list that users continually scan, search and reorder belongs on the work surface. A short list can share space with a summary. With many items, give the comparison columns enough room and let the summary occupy only the space it needs. Recheck this choice when navigation, zoom or a narrow window changes the available width.

Give totals a visible scope and keep their units. A single target can be affordable on its own and short of stock after earlier reservations. Label both views of that cost and make the contributing items inspectable. When the data cannot attribute a shared cost, show it once at the level the data supports.

### Object details

| User intent | Where the work fits |
| --- | --- |
| Repeat a frequent operation or compare a changing value across rows | Keep the control and its result in the row. A short list of choices can open in a popover. |
| Read a little more while comparing nearby items | Expand the relevant row or section. Keep the summary and the disclosure control together. |
| Inspect or edit one object and return to the same list | Open a drawer for that object. The [depot](../../../../ui/src/pages/depot.vue) keeps search, comparison and favorites on the page while one material’s stock history opens beside them. |
| Move through many records while consulting the same detail | Consider a persistent detail pane when the list and detail both fit. Give a distinct task with its own filters or comparisons a separate view. |
| Reorder, remove or edit several objects as one change | Keep the collection and the draft together. Keep save and cancel reachable and say which controls take effect immediately. |

Resolve the exact target before loading its details. An operator name and a specific skill can have separate native buttons. Opening a skill should reveal that skill even if another one ranks higher or loads first. Show loading and retry at the selected object. Keep the parent list usable on return.

For a short follow-up edit on the same object, use a step with a clear way back in the open surface. Keep one active focus scope. Closing the detail restores the filter, scroll position, selection and keyboard focus. If the edit removed the opener, move focus to a nearby result or the list. Check the return path with Escape and touch.

When a pane changes the number of columns, keep the opening item in view. Restore its earlier position on close unless the user has moved on. Keep the selected target and unsaved values with the object so resizing from a pane to a drawer and back preserves the edit.

On narrow or short windows, preserve the comparison and the next action first. A secondary summary can collapse to its meaningful counts. A detail can open from the bottom if its title, actions and selectors leave enough space to read and scroll the content. Verify with the longest relevant data and with a short result.

## Controls

- In an existing row or toolbar, use [InlineChoice](../../../../ui/src/components/InlineChoice.vue) for short text choices. Keep the field boundary, value and chevrons visible at rest. Group related options in the native select and leave confirmation to the owner. Use the full select for searchable or illustrated options.
- On narrow configuration pages the current category, search field and link to the other page share one line. Reclaim padding before shortening a label. Keep a visible field for typing, search and date entry.
- Use a link to navigate and a button to act. Name actions with a verb and an object when the object could be ambiguous. An icon alone suits a familiar action such as refresh. Give it an accessible name such as `刷新签到统计` and a [visible hint](surfaces-and-motion.md#hints-and-overlays). Give unfamiliar or destructive actions a text label.
- For [settings and task fields](configuration-pages.md#settings-controls-and-task-fields), choose the control by what the user is deciding. Let a menu fit its widest option within the viewport. A menu fixed to a short trigger can clip the option that distinguishes two choices.
- Open the control at the narrowest supported width. Keep the selected value and confirmation action reachable. For example, the [date range picker](../../../../ui/src/theme/mower.css) stacks its two calendars on small screens and keeps the actions visible while the months scroll.
- Prompt with `选择关卡` or `选择干员`. Explain an empty value's effect in the label or help, for example `留空则不切换`. A placeholder such as `不刷` looks like a saved choice.
- In selects, tags and previews, pair materials with [item icons](../../../../ui/src/utils/item_select.js) or [item URLs](../../../../ui/src/utils/itemIconUrl.js), operators with [avatars](../../../../ui/src/utils/op_select.js) and stages with their main drops through `stageIcons`. Size the image to the row or tag. Keep names readable when images fail.
