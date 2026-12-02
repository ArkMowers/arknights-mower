# Layout and Controls

Conventions for form rows, labels, menus and named objects across pages. Settings rows and task editor fields on the configuration pages follow [Configuration pages](configuration-pages.md#settings-controls-and-task-fields).

- **Connection Group Placement**: The capture and touch backends render outside the advanced identity form; the recovery budget and the boss key stay with the identity fields in the advanced settings. 设置 → 连接与启动 displays these settings directly as the 超时与重连 group; other device-editor callers retain their default advanced toggle. The read-only and save rules are stated in the help of the connection status tag, and the notice above the buttons carries preset-specific guidance only.
- **Label Column Width**: A device label plus its help icon needs a wider label column than the settings form's 120px default; at 120px the icon drops to a second line and every row grows taller.
- **Menu Width Follows Content**: A dropdown menu sizes to its widest option. Pinning it to the trigger width clips or shifts a longer option label.
- **Pictures for Named Things**: On every page, a select, tag list or preview that names materials shows item icons through `utils/item_select.js` or `utils/itemIconUrl.js`, one that names operators shows avatars through `utils/op_select.js`, and one that names stages shows main-drop icons through the stage plan's `stageIcons`. Size an icon close to the height of the tag or row that holds it.
- **Empty-Value Placeholders**: A placeholder prompts the choice, such as 选择关卡 or 选择干员. When an empty value has an effect, state it in the label or help, such as 留空则不切换, rather than as a placeholder that reads like a chosen value, such as 不刷.
