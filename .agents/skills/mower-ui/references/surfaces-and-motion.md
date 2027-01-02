# Surfaces and Motion

## Color and depth

Start with a neutral page. Give the eye one place to land, then use repeated alignment for scanning. In [current training](../../../../ui/src/growth/GrowthHero.vue), the operator portrait identifies the subject. Preserve familiar [game icons](../../../../ui/src/assets/growth/README.md) and their state colors. Check the rendered artwork alongside the original at its actual display size. Give text over artwork a surface with steady contrast. Check the smallest icon, number and status against both light and dark parts of the artwork in each theme. An unfinished skill can still be actionable. Use a readable shape or label for its state and a separate cue for selection. Keep names available when images fail.

| Role | Use |
| --- | --- |
| Content | Use `--mower-page` for the shared canvas and `--mower-surface` for a distinct object. Use `--mower-text` for values and `--mower-supporting-ink` for small labels and units. |
| Editable choice | Use `--mower-choice-surface` and `--mower-choice-border` at rest, then `--mower-choice-hover` under the pointer. Keep the menu indicator visible. |
| Action | Reserve the filled [primary button](../../../../ui/src/theme/mower.js) for the main action. Use `--mower-control-hover` on neutral controls. Check [label contrast](../../../../ui/src/theme/mower.test.js) in both themes and preserve a visible keyboard focus indicator. |
| Outcome | Pair explicit status text with `--mower-success`, `--mower-warning`, `--mower-error` or `--mower-info` according to meaning. A switch shows intent. A separate warning can explain why the enabled task cannot run. |
| Domain data | Reuse the feature palette and legend. In [基建报表](../../../../docs/subsystems/web-access.md#base-report-page), red means an increase and green a decrease. Keep the sign or direction legible independently of the color. |

The [app](../../../../ui/src/App.vue) sets theme variables on the document root so drawers and popups mounted under `body` inherit the same palette. Use [mower.css](../../../../ui/src/theme/mower.css) for custom elements. The `--mower-primary-ink`, `--mower-success-ink`, `--mower-warning-ink`, `--mower-info-ink` and `--mower-error-ink` colors keep small text legible on tinted backgrounds. Reuse the same label and color for the same state across views. Let scale and placement distinguish the current subject from routine rows. Reserve a warning or error treatment for a condition that needs attention. Distinguish a future target from a completed step with a different shape or label.

Pair `border-radius: var(--mower-panel-radius)` with `corner-shape: var(--mower-corner-shape)`. Use [corner()](../../../../ui/src/theme/corner.js) for theme radii. Circles and pills keep their round ends. For a dense sequence of settings, let spacing and a shared outline group the rows. For independent items, use a light border or a change of surface to show the clickable area. Keep a selected item distinct from its neighbors after the pointer moves away.

Use shadows where layers overlap. Match the depth to the separation, from a dragged row to a preview to a menu or drawer. Draw it once at the outer edge. A thin focus ring or a cutout around a portrait can separate adjacent colors without suggesting elevation.

## Hints and overlays

- Use `data-tip` for [plain hints](../../../../docs/subsystems/web-access.md#hover-tips). For menu options or details such as exact values behind rounded numbers, use [`tipProps(text)`](../../../../ui/src/utils/hoverTips.js) to expose the description to screen readers before hover or focus. Give icon buttons an `aria-label`. Keep `title` props for visible headings. Use [HelpText](../../../../ui/src/components/HelpText.vue) or `n-tooltip` for formatted help and leave `data-tip` off that trigger.
- Dark tips, hover cards, menus and chart hints need a lighter gray than the page and cards plus a thin light outline. Use the `--mower-tooltip`, `--mower-tooltip-text` and `--mower-tooltip-shadow` set for hints or the [log surface](../../../../ui/src/styles/logGlassSurface.css) for log overlays.
- Keep dialog actions reachable at high zoom. Let the body scroll and check that the last dropdown opens fully. Preserve [native title-bar access](../../../../docs/subsystems/desktop-window.md#modal-window-access). The watermark stays inside `n-layout-content`, clear of navigation labels.

## Feedback and movement

A press should change the affected control immediately. Keep the current data readable while its replacement loads and label a pending calculation. Move focus with a keyboard-reordered item and keep it clear of sticky actions. When a detail closes, wait for the focus trap to release before restoring the opener. Use 50–80 ms for a press and 120–200 ms for a small change of emphasis or progress. Prefer a transform or color change. Let another press interrupt it. Keep ready rows visible together and skip decorative movement under `prefers-reduced-motion: reduce`.

When changing a choice requires confirmation, keep the confirmed value visible. Show progress on the choice that started the save, even if several controls are locked. [useChoiceFocus](../../../../ui/src/composables/choiceFocus.js) holds keyboard focus in the group while its control is disabled. On success or failure it returns focus to the confirmed choice if the user stayed in the group.

| Situation | Response |
| --- | --- |
| First read | Keep known labels in place and reserve the heights of the expected rows. Use [LoadingSkeleton](../../../../ui/src/components/LoadingSkeleton.vue) with a spoken label for a group of inert shapes, or [placeholder blocks](../../../../ui/src/styles/skeleton.css) for individual values. Follow the [Arknights Mower Web Access subsystem description](../../../../docs/subsystems/web-access.md#page-loading-placeholders) for each page. |
| Empty result | State whether the chosen filters found nothing or the user has yet to add an item. Offer the corresponding filter change or add action where available. |
| Refresh and failure | Show progress on the initiating control. State what failed and how to recover near the affected data. If previous results remain visible, identify their scope. Keep a failed read distinct from a count of zero. When several rows can fail, track each error by record ID. Retry one row, change pages and return to verify that the other errors still match their records. |
| Drag | Keep a placeholder at the source. Reuse [drag styles](../../../../ui/src/styles/drag.css) for rows and tags and [card previews](../../../../ui/src/utils/dragPreview.js) for the plan editor and mood reports. Let the feature decide which objects can move. |

Use [smoothScroll.js](../../../../ui/src/utils/smoothScroll.js) for [vertical movement](../../../../docs/subsystems/web-access.md#smooth-scrolling). `App.vue` installs wheel handling once. Call `smoothScrollTo()` or `smoothScrollIntoView()` so 设置 → 界面 → 平滑滚动 controls programmatic scrolling too. Scroll movement follows that setting independently of `prefers-reduced-motion`. A local wheel handler calls `preventDefault()` or marks an ancestor with `data-native-wheel`. Read `pendingScrollTop()` or call `stopSmoothScroll()` before changing a position during wheel movement, as [taskPageScroll.js](../../../../ui/src/configuration/taskPageScroll.js) does.
