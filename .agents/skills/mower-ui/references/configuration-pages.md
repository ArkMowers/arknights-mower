# Configuration Pages

## Ownership and entries

任务配置 answers what runs, when and under which conditions. 设置 covers the instance and Mower itself. The [Arknights Mower Web Access subsystem description](../../../../docs/subsystems/web-access.md#configuration-pages) defines addresses, combined layout, scrolling, search and draft retention. Use the [UI state rules](../../../../ui/AGENTS.md#1-frontend-state--configuration-contracts) for saving and device selection.

- Add a task or category to [catalog.js](../../../../ui/src/configuration/catalog.js), its editor to [tasks](../../../../ui/src/configuration/tasks/) or [sections](../../../../ui/src/configuration/sections/) and its address to [the route manifest](../../../../ui/public/frontend-routes.json). [routes.js](../../../../ui/src/routes.js) reads the catalog. Group tasks by scheduler rhythm. Give a searchable settings group the same anchor in the catalog and on the group.
- Keep state, prerequisites and the reason for a warning in [taskState.js](../../../../ui/src/configuration/taskState.js). The title, navigation and 技能专精 control in 养成规划 share `taskState` and `setTaskEnabled`. Derive the title tag from `taskStatus` and settings summaries from [settingsOverview.js](../../../../ui/src/configuration/settingsOverview.js).
- If a task needs a setting, reuse its field and store value, as [DailyIntervalField](../../../../ui/src/configuration/kit/DailyIntervalField.vue) and [MaaPathField](../../../../ui/src/configuration/kit/MaaPathField.vue) do. Pass search anchors only in 设置 so the combined page has unique IDs.

## Page structure

[Configuration](../../../../ui/src/pages/Configuration.vue) hosts [TaskConfig](../../../../ui/src/pages/TaskConfig.vue) and [Settings](../../../../ui/src/pages/Settings.vue). When editing either, check [navigation and layout](../../../../docs/subsystems/web-access.md#configuration-navigation) in separate and combined views. Reuse `navigationOrder.js`, `NavigationOrderDialog` and `NavigationResizer` for saved order and width. Use [taskPageScroll.js](../../../../ui/src/configuration/taskPageScroll.js) for entry positioning. Keep the main sidebar independent.

Open a deep link while earlier sections are still loading. Check that the address, highlighted entry and visible heading agree when the content settles. Repeat the check and scroll away before loading finishes. Late results should leave the reader at the new position.

## Settings controls and task fields

Use [SettingsGroup, SettingsRow and SettingsNote](../../../../ui/src/configuration/kit/) for settings. Give each group one neutral surface and a thin outline, regardless of its row count. Separate neighbouring edits with a lighter divider. A note can carry its own status color. Use `SettingsGroup plain` when a drawer or a shared outer group already supplies the boundary.

In [运行](../../../../ui/src/configuration/sections/RunSection.vue), a line connects the three steps. Each step keeps its search anchor. Choosing 关闭模拟器 can reveal another row within the last step. Keep the menu aligned with the original label as the explanation wraps. Use the same width for adjacent short choices and numbers.

Let [settings.css](../../../../ui/src/styles/settings.css) arrange controls by group width. At 560px or less, keep a lone switch, a short choice or a number marked `settings-inline-number` beside the setting label. Put the explanation below both. Give previews and long inputs their own row. Use `stacked` for settings that always need the full width.

In a [TaskPanel](../../../../ui/src/configuration/TaskPanel.vue), use `TaskFields` and `TaskField`. Use `wide` for long inputs. Give the title switch a visible on or off position even when the status says 需要处理. For tasks without an enable switch, use a plain status label.

Order fields by dependency. Label the behavior, explain the consequence and align the control with that row. Connect its description with `aria-describedby`. Keep costs visible before activation. [养成规划](../../../../ui/src/growth/GrowthHero.vue) keeps the automatic crafting switch next to its dependent tasks and explains the scope of MAA 干员培养 in the adjacent help. A paused group names the prerequisite, what paused and which choices will resume.

Write short, direct Chinese. Name the task in the heading and use the description for the effect, scope or timing. For example, 不做处理 under 任务结束后 reads “保持当前画面，等待下一项任务。” Omit a description that would only repeat the label. Keep the same name in the row and search results. A row can name a task such as 发件测试 while its button names the action 发送测试邮件. Include that action in the row’s search keywords. Put setup steps and exceptions in a named disclosure or help control. Leave permissions, data loss, the affected instance and restart requirements visible before the user acts.

| User decision | Control | Example |
| --- | --- | --- |
| Enable one behavior | Switch | 跳过清除已读 |
| Pick a behavior in 设置 | Pass the row's `descriptionId` to [SettingsChoice](../../../../ui/src/components/SettingsChoice.vue). The field shows the current value and the row explains the outcome. | 任务结束后 |
| Compare layouts or themes | [SettingsPreviewChoice](../../../../ui/src/components/SettingsPreviewChoice.vue) shows the same content in each variant. A check marks the selection. Tab enters the group once and arrow keys move between available options. | 显示主题 |
| Compare choices beside a live preview | [SettingsSegmented](../../../../ui/src/components/SettingsSegmented.vue) | 软件版本显示 |
| Compare mutually exclusive task outcomes | Radio group with an outcome per label | [信用商店购物](../../../../ui/src/configuration/tasks/CreditShopTask.vue) |
| Add an optional modifier | Checkbox | 带线索号 |

Keep task parameters editable while the task is off. Stack groups in editing order, keeping long lists last. For an empty collection, use `task-empty` with the add action as in [加工站合成](../../../../ui/src/components/WorkshopManualSettings.vue). Check [task field behavior](../../../../docs/subsystems/web-access.md#task-parameters) and [settings rows](../../../../docs/subsystems/web-access.md#settings-page) at the width where controls move below labels.

In [DeviceSettings](../../../../ui/src/components/DeviceSettings.vue), keep 截图与触控 outside advanced identity controls. 设置 → 连接与启动 exposes 超时与重连, including recovery limits and 模拟器老板键. Other callers retain the advanced toggle. Keep the read-only and save rules in the status help and the preset guidance near the buttons. Allow enough width for [device labels and help icons](../../../../ui/src/components/DeviceProfileField.vue) to stay together.

## Running log page

Separate actions on the whole run from actions on an individual record. [Log.vue](../../../../ui/src/pages/Log.vue) positions modules, `RunningLogLayoutDialog` edits a draft and `stores/gui.js` owns the saved preference. Check [layout and fallback](../../../../docs/subsystems/web-access.md#running-log-layout) and [record presentation](../../../../docs/subsystems/web-access.md#running-log-presentation). For 今日任务, see [selection and display](../../../../docs/subsystems/web-access.md#task-configuration), `configuration/dailyStatus.js` and the [worker status fields](../../../../docs/subsystems/base-scheduler.md#29-worker-status).
