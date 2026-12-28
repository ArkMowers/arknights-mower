# UI Subtree Contract

Local contract for the Vue 3 frontend application under `ui/`. Use [mower-ui](../.agents/skills/mower-ui/SKILL.md) to choose a page layout, reuse controls and [review visible changes](../.agents/skills/mower-ui/SKILL.md#review-the-result).

## 1. Frontend State & Configuration Contracts

- **Persistent vs Ephemeral Isolation**: The configuration store (`conf.device`) persists only explicitly confirmed user selections. Selecting a detected instance saves its preset, paths, instance identity and identity verification fields before connection testing; failed readiness does not undo that selection. Manual identity edits, `last_serial` and `game_package` persist through a verified connection only. Non-identity settings (`screenshot_backend`, `touch_backend`, `recovery_timeout`, `recovery_attempts`, `recovery_local_wait`, `recovery_shutdown_wait`, `manager_query_timeout`, `simulator_hotkey`, `simulator_hotkey_delay`) persist on the user's edit. Candidate instance lists from `/device/candidates` remain ephemeral UI state.
- **Immediate Edit Payload**: An immediate save submits only the keys that one edit changed, so identity values edited in the same draft never reach the persisted profile.
- **Recovery Policy Binding**: Advanced recovery configuration (`recovery_timeout`, `recovery_attempts`, `recovery_local_wait`, `recovery_shutdown_wait`, `manager_query_timeout`) binds bidirectionally to backend defaults and recovery policies, without local shadow overrides.
- **Target Clearance**: Modifying preset or instance selections in the UI must immediately invalidate and clear `last_serial` to prevent stale endpoint reuse.
- **IPC Backend Coupling**: Selecting MuMu IPC capture backend automatically couples the touch backend to MuMu IPC; selecting alternative touch methods disables IPC capture.
- **Bound Instance Start**: Detection starts only a selected supported instance after a stopped verdict; multiple candidates require selection. MuMu Pro may open its manager application before this check. The independent connection test performs no lifecycle actions. AVD, redroid and Genymotion requests carry the current selected instance as immediate confirmation.
- **Task Switch State**: Task enable controls share the existing configuration and the rules in `configuration/taskState.js`. See [任务配置](../docs/subsystems/web-access.md#task-configuration-page) for the controls and their locations.

## 2. Pages and Navigation

- For a new page or navigation change, follow [Add a destination](../.agents/skills/mower-ui/references/navigation-shell.md#add-a-destination). For tasks and settings categories, use the [catalog procedure](../.agents/skills/mower-ui/references/configuration-pages.md#ownership-and-entries).

## 3. Build and Styling Pitfalls

- For **hover hints**, use [`data-tip` or HelpText](../.agents/skills/mower-ui/references/surfaces-and-motion.md#hints-and-overlays). DOM `title` and SVG `<title>` can open a second, native tooltip. Run `npm run test:tips` from `ui/` after UI changes.
- **ES Module Icon Imports**: `@vicons` icons come from the package's `es/` files (`@vicons/<pkg>/es/<Icon>`). The per-icon files at the package root and under `lib/` are CommonJS and render blank under the Vite 8 dev server; `no-restricted-imports` in `eslint.config.js` rejects them.
- **Scoped Global Selectors**: In a scoped style, put the whole selector inside `:global(...)`. This Vue version compiles `:global(.x) .y` to `.x` alone, which styles the root element instead of `.y`; [`scopedGlobalSelectors.test.js`](src/scopedGlobalSelectors.test.js) rejects such selectors.

## 4. Testing Discipline

- **Targeted Unit Testing**: From `ui/`, run only tests for modified components or utilities (e.g., `npm test -- src/utils/deviceSettings.test.js`). Use the [development guide](README.md#修改入口与定向验证) to find source and test entry points; follow the linked backend contract when the change crosses a configuration, device or scheduling boundary.
- Do not trigger full frontend build or end-to-end browser suites in rapid iteration loops.

## 5. Controlled Language

- UI labels, tooltips, and source comments adhere strictly to authoritative definitions in [CONTEXT.md](../CONTEXT.md).
