# Device Control Subsystem Specification

Authoritative specification of the Device Control Subsystem, defining discovery, transport protocols, session lifecycles, and fault recovery.

## Start with the affected operation

| Operation                              | Implementation entry                                                                                                                                                                                                                                                                                  | Focused offline verification                                                                                                                                                                                                                                                                                |
| :------------------------------------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | :---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Save or change the selected device     | [`/conf`](../../server.py), [`Conf.updated`](../../arknights_mower/utils/config/conf.py), [`DeviceProfile`](../../arknights_mower/utils/config/device_profile.py)                                                                                                                                     | [`device_config_tests.py`](../../arknights_mower/tests/device_config_tests.py) checks validation, endpoint clearance and save/reload.                                                                                                                                                                       |
| Discover, test or start an instance    | [`DeviceControl`](../../arknights_mower/utils/device/application.py) dispatches to [`DiscoveryService`](../../arknights_mower/utils/device/discovery.py), [`PreflightService`](../../arknights_mower/utils/device/preflight.py) and [`DeviceSession`](../../arknights_mower/utils/device/session.py). | [`device_discovery_tests.py`](../../arknights_mower/tests/device_discovery_tests.py), [`device_preflight_tests.py`](../../arknights_mower/tests/device_preflight_tests.py), [`device_session_tests.py`](../../arknights_mower/tests/device_session_tests.py) substitute vendor, ADB and clock observations. |
| Capture or recover after input failure | [`DeviceControl.capture`](../../arknights_mower/utils/device/application.py), [`ScreenshotSession`](../../arknights_mower/utils/device/screenshot_backend.py), [`Device.screencap`](../../arknights_mower/utils/device/device.py)                                                                     | [`device_screenshot_runtime_tests.py`](../../arknights_mower/tests/device_screenshot_runtime_tests.py), [`device_session_caller_tests.py`](../../arknights_mower/tests/device_session_caller_tests.py) exercise the application callers and failure handling.                                               |

Run only the relevant files from the repository root, for example:

```bash
python -m pytest arknights_mower/tests/device_preflight_tests.py arknights_mower/tests/device_session_tests.py -q
```

These tests establish policy and caller behavior with offline substitutes. They do not establish that a particular installed emulator launches, produces a usable Capture Frame or completes a game action. Use the [connection recipe](../cookbook/device-troubleshooting.md) for observed status and the [startup diagnosis](../cookbook/device-startup-stall.md) for incident evidence.

---

## 1. Domain Model & Interface Contracts

```mermaid
classDiagram
    class DeviceProfile {
        +String preset_id
        +String installation_path
        +String manager_path
        +String config_path
        +String instance_id
        +String topology_fingerprint
        +String last_serial
        +String screenshot_backend
        +String touch_backend
        +float recovery_timeout
        +int recovery_attempts
        +float recovery_local_wait
        +model_dump() Dict
    }

    class DeviceControl {
        +readiness() ReadinessResult
        +preflight(configuration) PreflightResult
        +start_bound(configuration) PreflightResult
        +capture() DeviceResult
        +capture_once() ndarray
        +close() DeviceResult
    }

    class DeviceSession {
        +DeviceProfile profile
        +ReadinessResult last
        +bind(profile)
        +observe() ReadinessResult
        +ensure_ready() ReadinessResult
    }

    class RecoveryPolicy {
        +int attempts
        +float timeout
        +float local_wait
        +float poll_interval
        +float shutdown_wait
    }

    class ReadinessResult {
        +String state
        +String serial
        +String code
        +String message
    }

    class PreflightResult {
        +bool ok
        +String status
        +String serial
        +Dict observations
        +PreflightError error
        +to_dict() Dict
    }

    DeviceControl --> DeviceSession
    DeviceControl --> PreflightResult
    DeviceSession --> DeviceProfile
    DeviceSession --> RecoveryPolicy
    DeviceSession --> ReadinessResult
```

The diagram selects current callable interfaces from [`application.py`](../../arknights_mower/utils/device/application.py), [`session.py`](../../arknights_mower/utils/device/session.py) and [`preflight.py`](../../arknights_mower/utils/device/preflight.py). `ReadinessResult.state` belongs to a session observation; `PreflightResult.status` and `error.action` belong to connection testing. Capture and resource closure belong to `DeviceControl`.

### 1.1 Persisted Configuration (`DeviceProfile`)

- An omitted ADB path uses the shared platform default and prefers Mower's bundled executable. Explicit custom paths and empty values remain selected. The [bundled ADB default decision](../../.agents/notes/archived/bug-fix/2026-10-07-bundled-adb-default.md) records the configuration boundary.
- Runtime package and endpoint observations belong to the session's profile copy. Startup, recovery and unrelated settings saves preserve the persisted user's selections, including when helper initialization fails.
- MuMu idle shutdown disconnects the owned client's verified endpoint. A closed session or released client skips transport cleanup without substituting the saved endpoint or starting recovery.
- [Transient vs Persisted Isolation](../../CODING_STANDARDS.md#transient-vs-persisted-isolation): Persists explicit user selections (`preset_id`, paths, instance identifiers, capture/touch backends, and recovery policy parameters). Transient discovery scans and active socket handles exist in memory only.
- [Target Rebinding Clears Endpoints](../../CODING_STANDARDS.md#target-rebinding-clears-endpoints): Resetting or changing any path, preset, or instance identity clears `last_serial` immediately, preventing stale endpoint reuse.
- [IPC Pair Cohesion](../../CODING_STANDARDS.md#ipc-pair-cohesion): IPC capture and touch backends operate as an indivisible pair.

### 1.2 Session Lifecycle (`DeviceSession`)

- `DeviceControl.run(defer_cancel_close=True)` retains the current session after operation cancellation so its owner can perform bounded compensation before scope exit closes it. The selection performance test uses this option; ordinary runs retain immediate cancellation close. Shutdown and device closure still reject further operations.
- [Failure Preserves Target Identity](../../CODING_STANDARDS.md#failure-preserves-target-identity): The session binds to a verified instance identity. If the target is absent, offline, or unresponsive, recovery attempts target that instance only, without silent fallback to other online devices on the host.
- [Shared ADB Guard](../../CODING_STANDARDS.md#shared-adb-guard): ADB operations route through [`guard_adb`](../../arknights_mower/utils/device/adb_client/server.py), verifying socket server availability without issuing implicit `kill-server` commands.
- Read-only Nox inspection never registers ADB transports. Runtime recovery of an unresolved Nox endpoint verifies its saved VM identity, reconnects only current enabled loopback ADB forwards, and confirms manager/direct boot identity before helper reconstruction. A selected `emulator-*` alias receiving an exact already-registered response performs targeted `-s serial reconnect` inside the registration deadline. The [bound endpoint registration decision](../../.agents/notes/archived/bug-fix/2026-10-01-adb-endpoint-registration.md) records these recovery boundaries and regressions.
- The session reports one user-visible line per connection state change — the selected device, the instance launch, the ADB connect and the successful connection — and keeps attempt counters, budgets and observation snapshots in the debug log.

### 1.3 Bound Instance Start (`DeviceControl.start_bound`)

- An explicit start request launches only the bound instance through its preset's own multi-instance manager and verifies the connection inside the session's single monotonic budget. It selects no other instance on the host.
- `MANAGED_INSTANCE_PRESETS` names the presets whose manager can launch the bound instance (`windows.mumu12`, `windows.ldplayer9`, `windows.ldplayer14`, `windows.nox`, `macos.mumu_pro`, `linux.waydroid`). Every other preset reports `start_unsupported` and keeps the manual launch.
- The request itself is the explicit launch consent: the manager can only launch the profile's own instance, and the endpoint it reports is verified before the profile is saved. The AVD, ReDroid and Genymotion routes keep their additional `confirmed_instance` token because their controllers start a target named in the request.
- The request persists nothing: the endpoint and package it verifies reach the device profile through the ordinary save path.
- The web UI uses `启动并检测` for a bound supported instance: it checks the target first and starts only after `instance_stopped` or `start_confirmation_required`, then verifies the connection. Multiple discovery candidates require selection; a unique candidate uses its explicit discovery binding. Other errors preserve their repair guidance.
- The dropdown also exposes `测试连接（只读）` and `启动并测试连接`. Confirmed-start controllers receive the selected instance in the immediate request; scheduled runs do not reuse that consent.
- MuMu Pro detection requests may pass the explicit boolean `start_manager` to `/device/discover` or `/device/preflight`. This action opens the selected installation's manager application once when official `mumutool port` reports `invalidPort`, and waits within six seconds for a valid inventory after the service port appears. A freshly opened manager may report an empty inventory before loading its instances. It sends no VM launch command before discovery and selection. Requests without that flag remain read-only; unsupported presets, invalid output, active runs and shutdown reject the action.
- Selected MuMu Pro session startup also prepares that manager within the session Recovery Budget. Manual serial profiles do not acquire automatic lifecycle control. Closing a selected VM keeps the manager application running; available `mumutool` calls never restart the manager. A starting VM without an ADB port, or a reported running VM whose port is not yet listening, stays booting inside the Recovery Budget. A manager-reported instance error retains the inventory and produces a selected-instance repair verdict without issuing lifecycle commands.

---

### 1.4 Held Gesture Capture

Selection page gestures use an endpoint callback on the selected input helper. The callback captures once without device recovery, starting 100 ms into a minimum 400 ms hold. Slow capture extends that hold within the existing input budget. Capture errors propagate after release; release errors retain uncertain-input handling. Release of the owned touch has a one-second cleanup budget independent of task cancellation. No-inertia gestures use the shared 400 ms hold. The [held-swipe capture decision](../../.agents/notes/implemented/simplification/2026-10-09-held-swipe-capture.md) records the shared gesture design and offline verification.

`DeviceControl.capture_once()` retains the session's effective screenshot backend, including standard ADB after DroidCast degradation, within the caller's input deadline. It performs no readiness recovery, helper rebuild or task-cancellation cleanup while touch remains held. The input boundary retains ownership until release; capture errors propagate through the existing gesture boundary.

<a id="game-foreground-observation"></a>

### 1.5 Game Foreground Observation

Normal `Recognizer.start()` acquisition checks the game foreground before collecting a new Capture Frame. A successful restore clears cached frames, matching results, scenes and scene-wait timers before capture. Supplied image bytes, cached frame reads and held-gesture frames do not initiate foreground recovery. Restoring an existing game keeps the current ADB foreground command; launching an absent game honors the configured launch mode. The foreground is checked again after restoration or launch, and an unconfirmed result prevents capture.

An empty focus response or `mCurrentFocus=null` requires a read-only window observation before deciding whether to restore or launch the game. If the game regains focus on its own, the check reports recovery so recognition refreshes its observations. If focus remains unavailable for 30 seconds or the caller's remaining I/O budget expires, the check ends with an error before issuing a restore or launch command. A subsequent restore or launch retains its own bounded game foreground confirmation. The [device foreground tests](../../arknights_mower/tests/device_tests.py) cover this decision using ADB responses.

The click-to-launch path checks for the confirmed MuMu launcher advertisement before sending the configured game-icon coordinates. Recognition requires the launcher foreground and the advertisement's `pic`, `member`, `memberText` and `close` controls in the captured UI hierarchy. The close-button bounds must belong to their observed parent. MuMu acquisition uses `uiautomator dump /proc/self/fd/1` with bounded standard output and preserves command failures and diagnostic output. One ADB close click uses the existing input-delivery boundary, followed by a read-only confirmation that the advertisement disappeared. UI inspection and closure share a ten-second deadline and the caller's remaining I/O budget.

After confirming advertisement absence, the click-to-launch path sends the configured game-icon coordinates. It preserves the user's launch mode throughout the operation. If UI acquisition fails or its bytes cannot provide a complete, readable hierarchy, the path checks whether the selected game is already in the foreground; otherwise it reports failure without further input. This also applies when acquisition fails after a successfully delivered close click. Direct game restarts use the same owned preparation operation, so UI acquisition failure is reported before generic device recovery. Cancellation, an exhausted deadline, failed resource cleanup, incomplete advertisement controls, a changed foreground or failed closure prevents the icon click. Uncertain close delivery is not replayed. The selected device remains unchanged, and the game foreground must be confirmed before capture.

Restoring a running game and launching an absent game through ADB or a custom command do not inspect or click launcher controls. They retain the configured target and confirm the game foreground before capture; unavailable launcher controls cannot prevent these operations.

These checks run with ordinary recognition and launch operations, without an independent polling task. They cover the confirmed MuMu launcher layout; other advertisements and a popup appearing after observation but before input remain outside this guarantee. No package or component is disabled, and no membership setting is changed. Focused offline evidence is in [MuMu popup tests](../../arknights_mower/tests/mumu_popup_tests.py) and [recognizer foreground tests](../../arknights_mower/tests/recognizer_foreground_tests.py).

An exact SystemUI ANR or error foreground permits one close click only after the Android UI hierarchy confirms the error dialog's title and `aerr_close` control in the same window. ANR confirmation also requires `aerr_wait`; neither that control nor an error dialog's restart control is clicked. The focus is checked again before input. A disabled close button may become enabled within the existing recovery deadline. Unknown, incomplete or ambiguous controls prevent input, and uncertain delivery is not replayed. UI hierarchy acquisition uses an owned temporary guest file, bounded output and shell cleanup. The close operation does not broadcast to other dialogs. A new SystemUI process and a valid foreground must be observed before game restoration, which reads the foreground again and follows the same restoration and launch rules.

SystemUI theme observations distinguish Android 12 and 12L output. Missing optional color-scheme fields and a valid zero resource sequence do not independently reject recovery. Known pending theme work must complete within the same deadline; default generated overlays additionally wait for their observed resource update. Custom overlay selections and an observed null wallpaper color do not require an unrelated resource-sequence change. These observations cover the supported output formats and do not promise that later external theme changes cannot affect the game.

After a successful foreground restore, and before the existing unchanged-scene timeout exits the game, the device checks Android input dispatch with `KEYCODE_UNKNOWN`. Each probe has a three-second limit. Only two failed dispatches, each followed by a successful one-second ADB echo, confirm UI unresponsiveness; cancellation, insufficient remaining budget, errors before command delivery and an unavailable transport do not authorize an instance restart. Ordinary static frames do not initiate these probes. Failed confirmation prevents capture and leaves the current scene timestamp and task intent available for device recovery.

An I/O timeout while recovering an exact SystemUI error foreground also permits input diagnosis before foreground restoration completes. After leaving the UI inspection scope, diagnosis retains the operation's original recovery deadline and any enclosing budget. The device, client, endpoint and Device Profile must remain unchanged throughout diagnosis. Cancellation, unconfirmed controls, insufficient budget and uncertain input delivery retain their existing failures. A responsive probe preserves the original foreground failure.

For a confirmed UI failure, application recovery releases its owned capture and input resources before restarting the original managed instance. If cleanup fails, the same Recovery Budget may restore shared ADB and reconnect the verified original endpoint before retrying the retained cleanup owner. This reconnect performs no simulator lifecycle action and creates no replacement helper. Unknown bindings, changed endpoints and unresolved cleanup prevent an instance restart. After cleanup, recovery validates the Instance Binding, confirms shutdown before launch, verifies readiness and fully rebinds helpers on the existing device object. A preflight rejection retains the device owner and restart record so a later recovery can repeat verification without another shutdown or launch. A responsive input probe completes recovery. Recovery never repeats an unconfirmed shutdown. If the input probe after rebinding again confirms that the UI is unresponsive, the next cycle evaluates that new failure under [Launch Protection](#launch-protection). Cancellation or uncertain instance identity prevents further lifecycle actions. Dispatch pauses for uncertain input remain in effect. Manual targets and presets without full restart authority retain a controlled failure. [Input response tests](../../arknights_mower/tests/device_ui_responsiveness_tests.py) exercise the diagnosis and recognition boundaries offline; [UI recovery tests](../../arknights_mower/tests/device_ui_recovery_tests.py) and [DroidCast tests](../../arknights_mower/tests/device_droidcast_tests.py) cover restart ownership, cleanup ordering and the lifetime of failure records.

## 2. Vendor Discovery & Compatibility Presets

The subsystem integrates platform-specific emulators through deterministic discovery mechanisms:

| Platform / Vendor           | Discovery Mechanism                                                              | Identity Verification                                                             |
| :-------------------------- | :------------------------------------------------------------------------------- | :-------------------------------------------------------------------------------- |
| **Windows MuMu 12**         | Registry query + `MuMuManager.exe info -v all`                                   | Index binding, canvas frame check                                                 |
| **Windows LDPlayer 9 / 14** | Registry query + `ldconsole.exe list2`                                           | Process PID cross-referenced with TCP listening port                              |
| **Windows Nox**             | `NoxConsole.exe list` + `.vbox` VM configuration                                 | VM machine UUID, `topology_fingerprint`                                           |
| **Windows BlueStacks 5**    | Registry query + `bluestacks.conf`                                               | `bst.instance.<key>.status.adb_port`                                              |
| **macOS MuMu Pro**          | Bundled `mumutool info all` lists instances; manual ADB serial remains available | Selected index and VM path fingerprint, current ADB port, standard preflight gate |
| **macOS / Linux AVD**       | `ANDROID_SDK_ROOT` + `emulator -list-avds`                                       | AVD name, owned process lifecycle tracking                                        |
| **Linux Genymotion**        | `gmtool version` + `gmtool --format json admin list`                             | Instance UUID, ADB serial binding                                                 |
| **Linux ReDroid**           | Local Docker socket (`/var/run/docker.sock`)                                     | Immutable container ID, host port mapping                                         |
| **Linux Waydroid**          | `waydroid status` session inspection                                             | Session IP endpoint, port 5555 verification                                       |

Windows MuMu 12 discovery and IPC share the manager locations `shell/`, `nx_main/`, `temp/main`, `temp/shell` and the installation root. Root resolution recognizes `temp/<pair>` and `.backup/<pair>` before root-level directories, preserves explicit manager paths and deduplicates installation sources. Location resolution runs no manager commands. The [layout decision](../../.agents/notes/implemented/bug-fix/2026-10-07-mumu-runtime-layout-manager.md) defines these rules.

---

## 3. Subsystem Invariants

- <a id="held-swipe-capture"></a>**Held Swipe Capture**: Selection page swipes acquire one Capture Frame during a shared 400 ms minimum endpoint hold, release the owned touch before reporting capture failure or cancellation, and never recover or replay input while held.
- <a id="performance-observation-isolation"></a>**Performance Observation Isolation**: Connection testing reads resource information only from its verified ready target through bounded read-only commands; unavailable information preserves readiness, cancellation propagates, and resource readings never recommend or modify modes or timing settings.

Connection testing returns transient CPU and memory fields under `observations.performance`; neither the payload nor the connection form derives a recommendation from resources. Host resources and capture latency do not select a mode. The [connection performance decision](../../.agents/notes/implemented/feature/2026-10-09-connection-performance.md) defines resource observation and unavailable-data behavior. The [in-game selection test](../../.agents/notes/implemented/feature/2026-10-10-game-performance-test.md) provides a recommendation that the user can explicitly adopt.

- <a id="recoverable-owned-cleanup"></a>**Recoverable Owned Cleanup**: Failed cleanup retains its original resource owners and retries only unfinished work. Recovery can restore the original Instance Binding through standard ADB readiness before retrying cleanup; cleanup and replacement consume one Recovery Budget. Successful cleanup clears the failure before new helpers are created, while unresolved cleanup blocks replacement and preserves foreign resources, Device Profile and shared ADB state.
- <a id="adb-default-cohesion"></a>**ADB Default Cohesion**: A Device Profile without an explicit ADB path uses the legacy platform default, preferring the bundled executable while preserving explicit paths and empty values through unrelated updates and save/reload.

- <a id="command-output-ownership"></a>**Command Output Ownership**: MuMu startup observations and default guarded ADB commands capture output through `manager_io.run_command` without pipe EOF waits. Each captured channel owns a temporary writer and an independently opened reader; collection never changes inherited writer positions or overwrites existing bytes. Windows readers share delete access with the writer, and both handles close through the command's cleanup stack. Captured stdout/stderr retain separate channels unless the caller requests merging; binary and text results and optional return-code checks retain subprocess semantics, with `universal_newlines` selecting text alongside `text`, `stdin=PIPE` receiving immediate EOF and `input` remaining rejected. The partial output a timeout carries follows that same binary/text selection; a fragment that cannot be decoded stays raw, because the timeout remains the failure the command reports. General captured output has a combined 32 MiB limit; `run_manager_command` retains merged binary output and its 1 MiB limit. The manager runner owns that merging and the return-code check, accepts the shared command call shape and rejects every other option instead of dropping it. An over-budget capture reports `CommandOutputLimit`, which is both a `ValueError` and a `subprocess.SubprocessError`, so the verdict stays a device failure rather than an application fault, and the manager budget keeps its repair step in that verdict. Polling and output checks use the command's monotonic deadline; an exhausted deadline rejects further execution. The runner normally kills only the owned command after timeout and attempts reaping for at most one additional second. The custom screenshot test owns the shell and its process group on Unix or Job Object on Windows. It checks output size while the command runs and terminates the group or Job Object during cleanup. Closing the temporary streams does not wait for a descendant. A captured file is removed once its last handle closes. Process creation remains subject to the operating system's interruptibility.
- The invariant governs the bounded runners that capture, input and preflight use. The `MuMu12IPC` compatibility class in `arknights_mower/utils/device/mumu12ipc/core.py` is not on those routes: those workers construct it through `object.__new__` for its renderer binding, and it uses the same capture runner for its manager queries with the configured query timeout.
- The [output reader repair](../../.agents/notes/archived/bug-fix/2026-10-03-command-output-review-repairs.md) records concurrent inherited-write coverage and offline execution seams.
- Device Control reports preflight start, helper initialization start and completed initialization at INFO. Connection readiness precedes these stages and does not imply initialized helpers. Preflight and MuMu input version DEBUG records identify commands or instances and effective timeouts. The [command deadline decision](../../.agents/notes/archived/bug-fix/2026-10-03-mumu-startup-command-deadline.md) records the confirmed offline defect and limits of incident attribution; the [diagnostic recipe](../cookbook/device-startup-stall.md) defines log collection.

- <a id="shared-adb-recovery"></a>**Shared ADB Recovery**: Direct sockets, guarded CLI commands, capture and input helpers, vendor delegation and MAA use the same shared local ADB server. No route starts an owned foreground server, reserves a private port, negotiates takeover or requires SDK 36. Compatible older and vendor binaries remain usable; client/server protocol mismatch retains a repair verdict without restarting a healthy server.
- Ordinary commands and read-only settings checks retain the [Shared ADB Guard](../../CODING_STANDARDS.md#shared-adb-guard): socket-level negotiation precedes CLI operations and implicit `kill-server` remains prohibited. Only the explicit host-recovery boundary permits a coordinated shared-server restart after at least two unanswered host handshakes sustained for at least thirty seconds. Target absence, offline status, boot delay and version mismatch alone never authorize restart; cancellation and caller budget exhaustion do not count as failed host observations.
- Shared ADB Guard observes the server for every guarded command. Local protocol versions use a process-local cache of at most sixteen entries only for absolute native executable paths with a verified file identity and SHA-256 content, up to 32 MiB. Eligible formats are ELF, PE, thin Mach-O and universal Mach-O with a bounded, validated architecture table and native slice headers. After obtaining an executable identity, lookup and version execution verify it again within the deadline; a mismatch rejects the command. Relative paths, script wrappers, unknown formats, malformed universal images, larger files, unavailable identity or contents and injected runners retain a fresh version command. Failed version queries are not cached.
- MaaTouch pipe completion and shutdown wake the current I/O waiter while retaining periodic budget checks and termination before pipe closure. The [MaaTouch performance recipe](../cookbook/maatouch-performance.md) provides offline measurements and their limits.
- `SharedADBHandshakeTimeout` supplies restart evidence unless recovery independently confirms service absence. Its `phase` identifies a stalled TCP connect or a stalled host response; an unspecified phase supplies no absence evidence. An unanswered connect alone does not prove that no live process owns the port, so it retains the full sustained-failure window. An unanswered response, including a partially delivered reply that stalls, retains that same window. A malformed response or a connection closed before the response completes preserves the answering process and supplies no restart evidence. A confirmed absent server permits guarded startup within the same budget without sending `kill-server` or waiting for destructive-restart cooldown; startup is distinct from restarting an existing service.
- On Windows, a connect-phase timeout permits a read-only native listener query within the current Recovery Budget. Successful IPv4 and IPv6 queries confirm absence only when no IPv4 loopback or wildcard listener and no IPv6 listener occupies the shared port. Any IPv6 listener preserves possible dual-stack occupancy; failed, malformed or unsupported queries retain the original timeout. Response timeouts never use this absence path. The raw socket probe still returns absence only for a refused connect. Cold startup, post-stop waiting and the final pre-start check use fresh observations through the same coordinator boundary; a completed stop alone does not establish port release. The shared lock, locked re-probes and protocol compatibility checks continue to govern startup.
- The attempt is recorded before the protocol stop request and the persisted cooldown applies. On Windows, a `SharedADBStopTimeout` permits termination only through a retained process handle after verifying the shared port owner and exact selected ADB executable. Port ownership and unanswered status are rechecked before termination. Healthy re-probes skip termination; changed ownership, executable mismatch, insufficient permissions, unsupported platforms and failed stop retain bounded recovery and no startup before confirmed port release.
- Restart coordination uses a host-shared cross-process lock and a persisted wall-clock cooldown, defaulting to thirty seconds and bounded between zero and sixty seconds. The host-failure window and current Recovery Budget use monotonic time. Lock waiting, probes, stop/start commands and post-start verification consume that budget and action limit. The coordinator re-probes under the lock before acting; a healthy server skips restart. Shared destructive-restart cooldown prevents concurrent processes and subsequent recovery cycles from repeatedly restarting the host service. Exhausted budgets, cancellation, coordination failures and unsuccessful post-start verification preserve a classified failure without another recovery loop. Explicit restart can interrupt other host ADB clients; ordinary failure handling never treats it as device-only cleanup.
- `DeviceControl` receives the coordinator through `adb_recovery`, constructed as `SharedADBRecovery` from `adb_client/shared.py`. Its `recover` call receives `timeout`, `cancelled` and `action` from the existing session budget and shutdown policy. The coordinator exposes `.generation` for restart observation across processes and has no `close` lifecycle.
- A verified healthy compatible server does not require the recovery lock or a writable coordination record. An unavailable or malformed record emits one warning and invalidates local helpers once; it never blocks healthy startup or authorizes a destructive restart. Explicit stop validates the `host:kill` acknowledgement before waiting for the listener to disappear.
- After a verified restart, each application session retains its original Instance Binding, revalidates that target and fully reconstructs capture and input helpers before dispatch, including when another process initiated the restart. A shared-server generation change remains pending until helper binding succeeds; failed frame verification never permits stale-helper reuse. [Pending Task Preservation](base-scheduler.md#pending-task-preservation) preserves scheduler state, pending tasks and uncertain-input pauses under the [scheduler recovery contract](base-scheduler.md#3-subsystem-invariants); the persisted Device Profile remains unchanged and uncertain input is not replayed.
- Whole-run completion, process shutdown and normal idle cleanup release only application-owned helpers, sockets and forwards, never the shared server. Active operations retain deferred cleanup and idempotent release. The [release and task retention decision](../../.agents/notes/implemented/bug-fix/2026-10-01-recovery-release-and-task-retention.md) retains its helper-cleanup and scheduler-preservation scope.
- The [shared ADB recovery decision](../../.agents/notes/implemented/simplification/2026-10-01-shared-adb-recovery.md) records the verified replacement contract and focused regression coverage.
- The [unanswered connect decision](../../.agents/notes/implemented/bug-fix/2026-10-06-unanswered-connect-restart-evidence.md) records connect-phase evidence and the preserved malformed-response verdict. The [verified listener stop decision](../../.agents/notes/implemented/bug-fix/2026-10-07-verified-adb-listener-stop.md) defines the Windows fallback after protocol stop timeout.

- The [shared idle recovery decision](../../.agents/notes/implemented/bug-fix/2026-10-01-shared-idle-recovery.md) defines cross-platform launch recovery, pre-input helper recovery and idle lifecycle ownership.
- Automatic idle shutdown uses the selected Device Profile and its lifecycle adapter. Index-based Windows MuMu and LDPlayer shutdown revalidates manager identity within the same command deadline; changed or ambiguous identity prevents shutdown without requiring ADB readiness. Binding failures leave this boundary as a classified verdict rather than entering scheduling recognition recovery. Unsupported presets remain manual, and AVD shutdown remains restricted to owned instances.
- <a id="idle-helper-cleanup-ordering"></a>Idle shutdown releases owned capture and input resources before requesting simulator shutdown. Cleanup failure prevents shutdown and retains unfinished cleanup for recovery. A stop adapter returning false after release restores the previously active session through verified startup; uncertain-input pauses remain in effect. Shutdown cancellation prevents further startup. The [cleanup ordering decision](../../.agents/notes/implemented/bug-fix/2026-10-13-idle-helper-cleanup-ordering.md) explains why offline errors remain failures.

- <a id="absent-target-cleanup"></a>**Absent Target Cleanup**: An exact selected-device-not-found response during permitted DroidCast cleanup does not create a permanent startup failure when guarded server-level forward inspection confirms no owned mapping remains. Host process and HTTP resources still close. Unknown transport errors, surviving owned mappings and host cleanup failures retain the cleanup-failure guard; foreign resources, Device Profile and shared ADB state remain unchanged.
- The [absent-target cleanup decision](../../.agents/notes/implemented/bug-fix/2026-09-30-droidcast-absent-target-cleanup.md) specifies cleanup ownership and subsequent startup regression coverage.

- <a id="settings-cancellation-isolation"></a>**Settings Cancellation Isolation**: Device settings discovery, connection testing, manager preparation and startup use context-local cancellation independent of `config.stop_mower`. They leave that task signal unchanged and remain cancellable by process shutdown or device closure. Each parallel discovery provider receives an independent copy of the caller's context. Scope exit restores the caller's policy; parallel task threads retain task cancellation. The shared HTTP boundary returns `device_operation_cancelled` for cancellation instead of an unhandled server error. Settings helper waits share the same scope and Recovery Budget.
- The [settings cancellation decision](../../.agents/notes/implemented/bug-fix/2026-09-30-device-settings-cancellation.md) specifies the shared cancellation boundary and its regression coverage.
- The [discovery worker cancellation decision](../../.agents/notes/implemented/bug-fix/2026-09-30-discovery-worker-cancellation.md) specifies independent provider contexts and real thread-pool regression coverage.
- Manager preparation checks the scoped cancellation policy before commands, during polling and before publishing success; in-flight commands retain their existing timeouts. The [manager preparation cancellation decision](../../.agents/notes/implemented/bug-fix/2026-09-30-mumu-pro-manager-cancellation.md) specifies these boundaries and their regression coverage.

- <a id="selected-instance-persistence"></a>**Selected Instance Persistence**: Choosing a detected instance saves its explicit identity before connection testing or startup. Failed readiness preserves the choice; a rejected identity save prevents startup and restores the previous saved Device Profile. Connection success alone saves the verified endpoint and game package. Manual identity edits remain drafts until validated, and candidate lists remain ephemeral.
- The [device selection persistence decision](../../.agents/notes/archived/bug-fix/2026-09-30-device-selection-persistence.md) records selection and retry coverage.

- <a id="startup-reconnect-budget"></a>**Startup Reconnect Budget**: Rejected ADB reconnects during initial startup or runtime launch readiness retain bounded retries and observation within the existing deadline for every supported preset. Reconnect retries verify the same Instance Binding without issuing another simulator restart. `DeviceSession._wait_ready` retries only unconfirmed connections, counts each reconnect in the existing action budget, and uses `_wait_local` before another attempt. Exhausted actions permit only read-only readiness polling until the same deadline; binding changes, shared ADB errors and cancellation remain terminal.
- The [MuMu Pro idle reconnect decision](../../.agents/notes/archived/bug-fix/2026-09-30-mumu-pro-idle-reconnect.md) records the shared readiness boundary and its regression tests.

- <a id="android-configuration-ownership"></a>**Android Configuration Ownership**: Android-managed settings remain authoritative through configuration load, import, partial update and save/reload. `Conf` removes the incoming desktop Device Profile before validation and derives its own profile from the installed Android adapter's validated native fields; Android partial updates use that same boundary instead of desktop binding validation.
- The Android adapter owns connection and MAA paths, capture and touch selections, simulator lifecycle settings, native appearance, screenshot history and service endpoint settings. Desktop profiles cannot restore instance identities, manager paths, vendor capture backends, recovery settings or hotkeys. `package_type` remains editable; profile-only imports preserve a supported `game_package` when `package_type` is absent. General task settings remain unchanged.
- Android backup import serializes the validated native settings and canonical Device Profile, preserving unknown backup fields without retaining desktop values in protected settings. Main and backup Base Plans, weekly plans and general task settings remain editable and support export/import round trips. Subsequent exports retain that same boundary; desktop backup serialization remains unchanged.
- Boundary rationale and verification are recorded in [Android Configuration Isolation](../../.agents/notes/implemented/bug-fix/2026-09-30-android-config-isolation.md).

- <a id="detection-startup-target"></a>**Detection Startup Target**: Detection starts only a selected target whose read-only check reports a stopped instance and whose preset provides startup control; ambiguous targets and other failures never trigger startup.
- The [detection startup decision](../../.agents/notes/archived/feature/2026-09-29-instance-detection-start.md) records immediate launch authorization and UI coverage.

- Windows MuMu 12 discovery and selected-instance checks use the manager's reported ADB endpoint. When a running instance has no reported port, they query the same manager with `adb -v <index>` within the existing query deadline, then recheck its identity, state and reported port against the current inventory. An address also reported by another running instance is rejected. A confirmed instance without an address remains available for explicit selection; an incomplete discovery never selects it automatically.
- A user can enter a manual address for the selected MuMu instance after acknowledging that port reuse can target a different device. The address is used only when the manager cannot provide one and is rejected if it conflicts with a reported address. It cannot be independently verified when the manager has no port. Selecting a MuMu instance records its creation time when available; a port failure on an existing binding carries that time into the manual draft. The multi-instance manager checks the selected instance before saving its address. Later startup and shutdown reject a changed or missing recorded creation time. When the manager does not report a creation time, or reuses one, replacement with the same index and name cannot be detected. The saved instance binding retains automatic startup and shutdown; shutdown checks manager identity without requiring an ADB port. Changing the binding clears the manual address. MuMu IPC is unavailable while that address is configured because its instance cannot be matched to the ADB target. The multi-instance manager exposes the address per instance, not as a shared setting.
- Empty manual address fields are omitted when saving configuration, so released versions that reject unknown Device Profile fields can read profiles that never used them. Before returning to such a version after selecting a MuMu instance with a reported creation time or saving a manual address, remove `mumu_manual_serial` and `mumu_created_timestamp`, if present, from the `device` configuration; the older version cannot use those options.

- MuMu IPC retains manager-verified creation time before starting the native screenshot worker, independently of the frame outcome. A successful frame observation carries dimensions and creation time together; a failed capture carries the same verified identity while preserving its original failure classification and budget. Preflight observations retain the first verified time on success or failure, and internal capture rebuilding uses it before another native attempt. Runtime connection and bound startup pin that identity to the session and subsequent capture profile without writing configuration. If helper initialization fails before a device handle exists, recovery of the same binding retains the session's verified time instead of replacing it with an empty persisted value; a changed binding, explicit creation time or manual address is rejected. An explicit new startup establishes a new observation. Later missing or changed creation times reject recovery before lifecycle commands. Reusing capture I/O clears the previous attempt's identity before another attempt; failures before any new capture do not reuse old I/O metadata.

- <a id="mumu-pro-verified-selection"></a>**MuMu Pro Verified Selection**: MuMu Pro discovery reads bounded `mumutool info all` output and exposes each distinct instance for explicit selection. The selected Device Profile saves the instance index and a Topology Fingerprint of its VM path. Connection and recovery query that index again; a changed path, malformed output, or duplicate ADB port fails before any fallback. The current port is used only for the confirmed instance. Start and stop verify the index and saved fingerprint before one literal single-index `open` or `close` command. Validation and command execution share a deadline; uncertain commands are not replayed. Manual serial profiles cannot start or stop instances.
- The [MuMu Pro instance selection decision](../../.agents/notes/implemented/feature/2026-09-30-mumu-pro-instance-selection.md) records output validation and multi-instance coverage.

- <a id="mumu-pro-manual-binding"></a>**MuMu Pro Manual Binding**: Without a selected instance fingerprint, `macos.mumu_pro` checks only the user's saved ADB serial with the standard preflight gate. Missing, offline, or mismatched targets never select another online device. A different instance that later reuses that serial cannot be distinguished in manual mode. Saved installation and manager paths do not gate manual ADB validation.
- The [MuMu Pro connection repair](../../.agents/notes/implemented/bug-fix/2026-09-30-mumu-pro-manual-binding.md) records the regression and focused coverage.

- <a id="classified-failure-isolation"></a>**Classified Failure Isolation**: Classified device failures, including Temporary Preparation errors, request owned resource cleanup and expose their structured verdict without requesting application shutdown.
- <a id="recovery-cycle-continuation"></a>**Recovery Cycle Continuation**: Failed finite Recovery Budgets retain the selected Instance Binding and repeat only after cancellable cooldown. Verified readiness supersedes an unconfirmed reconnect response. Shared ADB and identity failures pause target operations without selecting another endpoint. Idle wakeup device failures return to Device Control recovery without MAA task error reporting, preserving pending tasks and uncertain-input pauses.
- <a id="pre-input-helper-recovery"></a>**Pre-Input Helper Recovery**: A control helper unavailable before input recovers only after same-target validation within the Recovery Budget. Probe uncertainty does not authorize input. Input-only recovery rebuilds the selected control helper while preserving healthy ADB and capture resources; MuMu IPC retains paired recovery. Actual cleanup failure blocks replacement. Uncertain delivery interrupts the operation without replay; ordinary graph navigation re-observes the scene within its existing call, while unverified side effects pause device dispatch.
- The [recoverable failure contract](../../.agents/notes/implemented/simplification/2026-10-01-recoverable-device-failures.md) records recovery ownership and verification.
- The [idle wakeup recovery decision](../../.agents/notes/implemented/simplification/2026-10-07-idle-recovery-boundary.md) defines the MAA handoff boundary.
- Input surface mismatch or unreadable display state keeps the settings interface available. Failed compensation retains its recovery record. Unclassified internal faults still request coordinated application shutdown.
- The [preparation failure decision](../../.agents/notes/archived/bug-fix/2026-09-30-preparation-failure-isolation.md) records the classification boundary and regression coverage.

- <a id="uncertain-input-delivery"></a>**Uncertain Input Delivery**: ADB input whose transmission or acknowledgement is uncertain fails without automatic command replay; the input boundary reports a structured delivery-unknown failure.
- <a id="accepted-archive-drain"></a>**Accepted Archive Drain**: Shutdown preserves accepted screenshot and archive work until the common flush deadline; work discarded after that deadline is counted and starts no further file writes.
- <a id="archive-observation-cohesion"></a>**Archive Observation Cohesion**: Regression assertions spanning an error manifest and invalidated log files acquire the store's archive lock after observing the relevant archive transition.
- <a id="encoded-recent-cache"></a>**Encoded Recent Cache**: With ordinary history disabled, the recent error context retains encoded frames under its count and byte limits; capture submission performs no encoding and pending raw frames remain bounded.
- <a id="shared-frame-encoding"></a>**Shared Frame Encoding**: Each admitted RGB snapshot has at most one encoding attempt; `ScreenshotStore` releases the source snapshot after that attempt, and preview, history and error context share its encoded bytes. Admission remains bounded and newer previews progress independently.
- <a id="error-notification-evidence"></a>**Error Notification Evidence**: Every ERROR notification emits a log record before mail configuration checks or delivery; screenshots are archived only when the caller explicitly identifies a visual failure, independently of email enablement.
- `send_message` logs ERROR notification detail before email configuration checks. Its keyword-only `archive_screenshots` argument defaults to false; visual failure callers explicitly pass true to use the existing log handler and archive store. Training arrangement rejection and confirmation timeout request screenshots. Ordinary configuration and transport error notifications retain diagnostic logs without requesting screenshots. Custom subjects retain the error body in diagnostic detail. INFO and WARNING notifications retain their existing delivery policy without automatically creating error archives. Existing overlapping-window merging combines adjacent error records. The [notification archive decision](../../.agents/notes/archived/bug-fix/2026-10-02-mastery-panel-identity-and-archives.md) records the regression coverage.
- The [shared screenshot encoding contract](../../.agents/notes/implemented/simplification/2026-09-29-shared-screenshot-encoding.md) specifies ownership and offline verification.
- The [capture, input and startup decision](../../.agents/notes/implemented/bug-fix/2026-09-29-preservation-review-repairs.md) records behavior and verification for archive handling, uncertain input and device preparation. The [shared boundaries](../../.agents/notes/implemented/simplification/2026-09-29-preservation-repair-boundaries.md) describe their ownership.

- <a id="capture-recovery-separation"></a>**Capture Recovery Separation**: Normal frames use a fresh per-operation deadline; a degraded ADB backend verifies its bound target without invoking the replaced capture helper. Held captures retain the effective backend without recovery, and input-only repair never counts as capture reconstruction.
- `DeviceResult.helpers_rebuilt` records successful full helper construction or rebind. Screenshot recovery uses that evidence to skip its own rebuild; action counts and input-only repair do not establish capture reconstruction. DroidCast diagnostics retain the expected forward and up to four mappings for that local port, and successful degradation logs its cause once per transition. The [degraded held-capture repair](../../.agents/notes/archived/bug-fix/2026-10-10-droidcast-degraded-held-capture.md) records the incident limits and offline evidence.
- Task startup that permits DroidCast installation also runs `dumpsys deviceidle whitelist +com.rayworks.droidcast` on the verified target after compatible-version confirmation, including an already-installed compatible package. Read-only preflight and version checks never change this exemption. A failed command reports `droidcast_whitelist_failed` through the existing screenshot failure path. The Android exemption persists independently of the Device Profile and helper lifetime.
- Capture diagnostics preserve the initial failure before recovery and separately report failure in readiness recovery, helper reconstruction or the first capture after reconstruction. Each diagnostic includes the error code, elapsed incident time and at most 1000 characters of detail. DroidCast HTTP timeouts identify header or body reading, the local port, startup state, received-byte count and helper exit status. Diagnostic reporting adds no capture, command, retry or deadline.
- The first screenshot recovery, rebuild and degradation share the current Recovery Budget. Subsequent degraded frames validate target identity, boot completion and the actual ADB frame within a new operation deadline. Instance commands never exceed the lesser of their remaining local deadline, the enclosing Recovery Budget and the command limit.
- Immediate backend edits compare against the saved Device Profile to preserve IPC pairing while identity drafts remain unpersisted.
- The [session configuration and recovery record](../../.agents/notes/archived/bug-fix/2026-09-29-session-review-repairs.md) lists the offline regression coverage.

- <a id="capture-preset-compatibility"></a>**Capture Preset Compatibility**: Configuration updates reject incompatible vendor capture presets; capture entry points also verify the host, and UI preset changes clear incompatible capture and coupled touch selections in the draft.
- <a id="ld-capture-binding"></a>**LD Capture Binding**: LD screenshot enhancement verifies the selected ADB endpoint against the selected instance and accepts frames only while its process identity and 1920×1080 dimensions remain unchanged.
- The [LD capture decision](../../.agents/notes/implemented/feature/2026-09-29-ld-capture.md) defines the vendor boundary and its [shared process lifecycle](../../.agents/notes/implemented/simplification/2026-09-29-native-capture-owner.md).

- <a id="launch-protection"></a>**Launch Protection** applies to automatic restarts for connection, capture and UI failures. `DeviceSession` checks the bound instance and its configured startup interval immediately before issuing a shutdown.
- `DeviceControl` supplies `simulator.wait_time` to `DeviceSession.bind`. The session starts a monotonic timer when it issues a launch, even if the manager fails to acknowledge the command. For an externally started instance, the timer starts when the session first observes a manager reporting startup, a pending instance endpoint or an incomplete Android boot. Repeated observations and recovery of the same Instance Binding preserve the timer. A different binding clears it.
- Readiness checks continue during the interval and can succeed early. Cancellation or an exhausted Recovery Budget ends the current wait without authorizing an early shutdown. A later cycle honors the remaining interval.
- The advanced device form edits `simulator.wait_time` independently of `recovery_timeout` (the entire Recovery Budget) and `recovery_local_wait` (the local observation window after a reconnect). Saving the interval preserves unconfirmed identity drafts.
- <a id="archive-deletion-cohesion"></a>**Archive Deletion Cohesion**: Error archive deletion holds the store's archive lock and cancels its queued writes and active windows before late frames can recreate it.
- <a id="archive-error-isolation"></a>**Archive Error Isolation**: Invalid metadata in one error archive produces a diagnostic without terminating the archive worker.
- `ScreenshotStore` owns both expiry and capacity retirement. `ScreenshotCleanup` advances bounded batches of ordinary frame files and leaves error archives to the store.
- The [behavior preservation decision](../../.agents/notes/archived/bug-fix/2026-09-29-upstream-behavior-preservation.md) records the restored contracts and offline verification.

- <a id="startup-budget-isolation"></a>**Startup Budget Isolation**: Each new device startup establishes its Recovery Budget before preparation; preparation, readiness, validation and helper initialization share that deadline without inheriting a previous run's deadline.
- Preparation exhaustion prevents display and frame readiness probes and releases acquired resources. Readiness uses the deadline established before preparation, including on the first startup.
- Before preparation acquires a serial lease or reads display geometry, the session resolves ADB and confirms the selected Instance Binding's current online endpoint within that deadline. Startup and recovery prepare that endpoint before display and frame validation, including when the saved endpoint is empty or obsolete. Repeated observations of the same endpoint retain its lease; changing endpoints completes existing compensation and releases the old lease before acquiring the new one. Single-run Temporary Preparation authorization remains tied to its explicitly selected physical serial. The resolved path and endpoint remain in the session copy without overwriting the persisted Device Profile; read-only settings observations do not acquire preparation resources.
- A failed preparation close retains its lease and any unclosed native handle for another cleanup attempt. Repeated close retries that owner even after device helpers are closed. Without active Temporary Preparation, startup or recovery completes pending cleanup and acquires a new lease before reusing the same endpoint; a partially released lease never authorizes display or frame reads. Interrupted Temporary Preparation ends the run and requires fresh authorization.
- The [startup budget decision](../../.agents/notes/archived/bug-fix/2026-09-29-startup-recovery-budget.md) records the implementation and offline verification.

- <a id="lifecycle-command-isolation"></a>**Lifecycle Command Isolation**: Simulator lifecycle commands pass literal argument lists without a shell and act only on an explicitly identified instance; unavailable instance control fails without a host-wide action.
- Windows MuMu offers only the `windows.mumu12` preset, labeled **MuMu 12**. Retired MuMu 6 configurations load as `manual.other` with the endpoint and game confirmation cleared; no MuMu 6 discovery or lifecycle adapter is registered.
- The [preset support decision](../../.agents/notes/implemented/simplification/2026-09-29-emulator-preset-support.md) records MuMu 6 removal and LDPlayer 14 capture coverage.
- The [command isolation decision](../../.agents/notes/implemented/bug-fix/2026-09-29-review-command-isolation.md) records the instance identification and command argument requirements and their offline verification.

- <a id="native-back-dispatch"></a>**Native Back Dispatch**: When the selected touch backend is MuMu IPC, Android BACK uses the owned MuMu IPC worker; an uncertain result interrupts the operation without input replay or ADB fallback.
- `Device.send_keyevent(4)` selects the transport from the configured touch backend and dispatches `MuMuInputSession.back()`, which maps Android BACK to native MuMu key `1`. Temporary helper removal during recovery does not alter this selection. Key down and key up share the existing bounded worker and the session input failure boundary.
- Other Android keycodes use ADB. `TouchFailure.backend` records the selected touch backend, while `TouchFailure.transport` identifies the transport that failed. ADB failure diagnostics name ADB and direct the user to check the ADB connection.

---

The [Recoverable Device Cleanup decision](../../.agents/notes/implemented/bug-fix/2026-10-08-recoverable-device-cleanup.md) specifies retained cleanup ownership and retry verification.

## 4. Capture Frame Contract & Storage

- ADB gzip capture shares one deadline across guarding, SDK query, frame read and decoding. Each remaining timeout is clamped to the initial effective capture budget and any parent I/O budget. The [capture timeout decision](../../.agents/notes/archived/bug-fix/2026-10-02-capture-timeout-clamp.md) records the cross-platform boundary test.
- Runtime `Device` captures reuse the SDK-derived raw-header layout only after a complete successful frame, within the same owned ADB path and serial. Screenshot rebuild, reconnect, successful recovery, interruption and close discard that session; a changed ADB path or serial starts another. Capture failure or cancellation clears its verified layout. Ordinary ADB and degraded standard frames share this session. Independent `capture_adb_frame` calls, including preflight and readiness probes, still query SDK for every frame. [Capture-session tests](../../arknights_mower/tests/adb_capture_session_tests.py) verify reuse, invalidation, frame validation and per-frame deadlines offline.
- Session command windows and shared ADB probes, explicit stop requests, guards and CLI execution cap every remaining timeout at the caller's initial budget. Repeated equal clock samples cannot enlarge a timeout through floating-point rounding; elapsed time still reduces the shared deadline and expiration prevents subsequent I/O.
- **Canvas Frame Standard**: All screenshot capture backends (ADB raw, ADB gzip, DroidCast HTTP, MuMu IPC, and LD screenshot enhancement) yield an uncompressed `(1080, 1920, 3)` `uint8` RGB matrix.
- **Vendor Compatibility**: MuMu screenshot enhancement requires Windows MuMu 12 and paired MuMu touch. LD screenshot enhancement (`ld_native`) requires Windows x64, LDPlayer 9 or 14, its installed `ldopengl64.dll`, and a `list2` result with confirmed 1920×1080 dimensions. LD touch remains scrcpy or MaaTouch. Unsupported configurations fail without another backend being selected.
- **LD Capture Lifetime**: Preflight owns a temporary capture session; runtime reuses its native worker until rebuild or close. Manager queries verify process identity and dimensions around each frame within the same deadline. LD capture checks the selected endpoint through the existing LDPlayer resolver before opening the DLL. The worker converts bottom-up BGR to RGB and never invokes emulator lifecycle commands.
- **Bounded In-Memory Slot**: Web UI live preview uses an atomic single-frame slot with background JPEG encoding, avoiding frame queuing latency.
- <a id="jpeg-process-isolation"></a>**JPEG Process Isolation**: `ScreenshotStore` owns a reusable primary JPEG child and at most one auxiliary child, with one frame in flight per child. History uses the primary. Preview also uses it when immediately available and starts the auxiliary only while the primary is busy. The store reclaims the primary after five minutes and the auxiliary after thirty seconds without completed work, checked at most one second later. Active encoding keeps its child. The last encoded preview and retained archive context remain available. Later frames can start a new child in a slot after the previous one has fully exited. Each child uses a fixed shared mapping with at most 6,220,800 input bytes and 8,294,400 output bytes. Only a 16-byte request identifying dimensions, channels and output mode, a five-byte result header and at most 512 error bytes pass through the control channel. Existing admission limits remain authoritative and the encoding children add no frame queue.
- Pillow directly encodes RGB or grayscale snapshots to JPEG using quality 75. History, recent context and new error archives retain these JPEG bytes; legacy PNG files remain readable, exportable and subject to cleanup. Live preview uses JPEG quality 75 as well. The public `image.img2bytes` retains its ndarray result for mail attachment compatibility. Child imports exclude OpenCV, NumPy, device state, configuration and GUI initialization; the source module and the frozen `--jpeg-encode-worker` dispatch enter the same worker.
- Diagnostic snapshot copying that raises `MemoryError` drops only that optional snapshot and reports a rate-limited error without retaining its traceback. The successfully captured RGB and grayscale observation remains available to recognition; capture and recognition failures keep their existing propagation.
- Child startup, shared input transfer, complete control messages and encoding share a five-second monotonic budget, including a reserved reaping allowance. A child exit, encoding error, malformed result or timeout releases the failed frame without retry; a later frame may create a replacement child. A shared snapshot retains [one encoding attempt](#shared-frame-encoding); preview, history and error context reuse its encoded bytes. Failed encoding leaves the last successful preview and its ETag intact; an empty preview remains HTTP 204. These failures do not change Instance Binding or enter device recovery.
- Closing screenshot storage reserves child cleanup within its common flush deadline and interrupts active control I/O. On Windows 10 and later, each encoding slot owns a separate noninherited `KILL_ON_JOB_CLOSE` Job. `CreateProcess` assigns that Job atomically before the suspended launcher resumes, so launcher descendants share ownership without an unowned startup interval. Timeout and close terminate that JPEG Job and await all its processes within the remaining deadline. Job membership is confirmed before retaining synchronization handles; those handles must signal complete termination before a replacement can start, because accounting can reach zero during native teardown. Parent death closes the sole Job handle in the kernel, including when native encoding holds the GIL. Both mapping-file handles use delete-on-last-handle access, so abrupt parent and child death also remove the file; there is no per-slot temporary directory. Only JPEG launchers and their descendants belong to these Jobs; device and shared services keep their existing owners. The portable control-channel EOF watcher requires the GIL and cannot cover a native call holding it. Cleanup failure retains ownership and prevents a replacement child from accumulating. The [encoding isolation decision](../../.agents/notes/implemented/architecture/2026-10-12-isolated-screenshot-encoding.md) records the separate failure boundary and offline evidence. Other native recognition calls still run in the main instance; JPEG isolation does not contain their failures.
- **Ring Buffer Eviction**: Historical frames enqueue into a bounded worker ring buffer, encoding to disk (`screenshot/YYYYMMDD-HH/`) with fixed capacity ceilings and rolling hourly cleanup.

- <a id="single-archive-limits"></a>**Single Archive Limits**: Each error archive admits at most 512 MiB in total, including its manifest and saved logs. Image admission reserves 128 KiB for metadata. These limits apply to live frames and copied historical frames even when the configured global archive limit is zero. Reaching a limit omits further images or logs, emits a rate-limited warning and marks the existing manifest as truncated when space permits. Saved log snapshots stream up to 8 MiB of valid JSON. Archive downloads include only retained archive images, apply the same total-byte limit to legacy archives, reserve space for ZIP metadata and disclose omissions in their explanation file. Ordinary time-range exports keep their separate requested scope. Live preview remains available when archive admission stops.

- <a id="archive-context-budget"></a>**Archive Context Budget**: With ordinary history disabled, encoded recent context retains at most 16 frames and 32 MiB, and all queued and active archive tasks together reserve at most a further 32 MiB of frame references to that context using the store's `max_recent_bytes` limit. Each reservation sums the sizes of the frame references its task holds, so a frame buffered by several overlapping tasks is reserved once for each task. An accepted task keeps its reservation through success or failure; task completion, deletion and shutdown release each reservation exactly once, so `archive_buffer_bytes` matches the references still held, never becomes negative and returns to zero after the last release. A new task that would exceed the budget omits its buffered context while retaining the error record and normal subsequent-frame admission; `/screenshot/stats` counts each omitted reference in `archive_buffer_dropped`, so a shared frame omitted by several tasks counts once for each task. The live preview and existing history queue retain their independent bounds. [`runtime_memory_tests.py`](../../arknights_mower/tests/runtime_memory_tests.py) and [`screenshot_tests.py`](../../arknights_mower/tests/screenshot_tests.py) exercise stalled archive I/O, repeated errors, deletion, shutdown, reference accounting and the per-task omission count.

---

## 5. Readiness Classification & Bounded Recovery

### 5.1 Readiness Classification

The session classifies device health into deterministic verdicts via [`ReadinessResult`](../../arknights_mower/utils/device/session.py):

- `absent`: Simulator process not running or executable missing.
- `offline`: Process active but ADB daemon unresponsive.
- `booting`: ADB connected but `sys.boot_completed != 1`.
- `ready`: Device fully booted and canvas frame matches `(1080, 1920, 3)`.

### 5.2 Bounded Recovery Execution

The default `manager_query_timeout` is ten seconds in new Device Profiles, legacy
migration and the settings form. Explicit saved values survive unrelated edits
and configuration round trips. The production MuMu 12 `info` query uses this
per-command limit, and bound-instance MuMu 12 connection tests allow the selected
limit. LDPlayer and Nox endpoint validation retains its existing three-second
per-command bound. Recovery and idle shutdown clamp commands to their remaining
budgets.

Read-only manager query timeouts produce the retryable `manager_timeout` verdict.
This includes MuMu's per-instance ADB address query and inventory recheck, even
when a MuMu IPC frame preflight invokes them. A one-shot connection test reports
the timeout without retrying capture; invalid or conflicting addresses retain
their distinct repair verdict.
Initial readiness and local observation after reconnect continue polling the same
Instance Binding within the Recovery Budget without spending additional action
attempts. Runtime preflight and the instance check before a UI-triggered restart
also retry these timeouts within that budget. Before repeating runtime preflight,
MuMu rechecks the selected instance and endpoint; its IPC preflight also checks
the saved or session-observed creation time. A newly observed creation time stays
in the session copy without updating user configuration. A later stopped verdict
follows the existing startup policy. Binding
changes, Shared ADB Guard failures and cancellation remain terminal. Idle shutdown
timeouts return an unconfirmed stop and never record successful shutdown. The
[shared idle recovery decision](../../.agents/notes/implemented/bug-fix/2026-10-01-shared-idle-recovery.md)
records the rationale and focused verification.

When a device becomes unresponsive or disconnected:

1. `DeviceSession` evaluates the configurable [`RecoveryPolicy`](../../arknights_mower/utils/device/session.py).
2. Attempts reconnection up to `recovery_attempts` within the monotonic budget `recovery_timeout`.
3. Observes readiness for up to `recovery_local_wait` after a local reconnect, stopping the wait as soon as the target is ready.
4. If the budget exhausts without reaching `ready`, the current recovery cycle returns a structured failure. Task supervision retains the scheduler and pending tasks and waits through a cancellable 30-second cooldown before another finite cycle; no failed cycle selects another instance or expands its own deadline.
5. Ordinary navigation re-observes the Capture Frame before selecting a new edge. An uncertain side effect pauses dispatch while task supervision rebuilds the owned DeviceSession, observes actual facility state and checkpoints before existing solver reentry. Cancellation remains available; the original input is never replayed. The [shared observation boundary](process-recovery.md#dispatch-recovery) defines recovery of the pending high-level task.

If readiness checks exhaust the reconnect attempts or time without a valid Capture Frame, the next recovery cycle can check the same endpoint with [standard ADB capture](../../arknights_mower/utils/device/screenshot.py) after [Launch Protection](#launch-protection) expires. A second capture failure can trigger a restart of the bound managed instance. A valid frame, a changed binding or endpoint, or a preset without restart authority prevents that shutdown. The same rule applies before the device opens, including on wake from idle shutdown. After a restart during startup, preflight and device initialization still have to succeed.

For every capture backend, the standard ADB recovery probe has up to 20 seconds within the remaining Recovery Budget. Each socket operation has a 10-second limit. Ordinary ADB capture retains its 10-second deadline. A connection reset or a disconnect before the complete ADB status or first screenshot byte arrives allows another attempt within the current Recovery Budget. These interruptions, failed SDK queries and explicit ADB rejections cannot authorize shutdown. After ADB accepts the screenshot command, a recovery probe must wait 10 seconds without a first byte to confirm a stall. A shorter wait allows another check. A timeout after partial output or a decoding error counts as a capture failure.

When the actual landscape frame matches the effective Android display size but differs from 1920×1080, the session reports the dimensions and continues checking frames without restarting the instance for that mismatch. The effective size uses the override from `wm size` when present, otherwise the physical size. Android can report that size in portrait order. The session compares its longer side with the width of the landscape frame and preserves the actual frame orientation. A persistent portrait frame or a size mismatch that the display settings do not explain can still trigger recovery. A valid Capture Frame satisfies the display check regardless of the reported size.

For ADB screenshots within the decompression limit, the decoder checks gzip integrity and pixel length before reporting a size mismatch. If both the declared frame size and the decompressed data exceed the byte limit, the decoder stops at the limit and uses the header dimensions only for diagnosis.

Recovery releases owned helpers before restarting the bound managed instance. If the final manager query times out before shutdown, recovery discards the previous observation. It rechecks the instance and probes the standard ADB frame on a ready endpoint within the remaining Recovery Budget. A valid frame cancels shutdown. Once recovery has issued a shutdown command, it waits for confirmation without repeating the command.

Each further restart requires a fresh observation after the configured startup interval. The recovery timeout limits the work in one cycle and does not extend that interval. An instance that stopped needs only a launch. An instance still starting or running with no ready Android endpoint or another failed standard ADB capture can undergo another shutdown and launch. If the cycle ends before issuing the command, the next cycle rechecks the instance.

When standard ADB is ready after restart but DroidCast cannot return a frame, recovery can continue on standard ADB. It verifies the same endpoint, package and standard screenshot during preflight, rebuilds the connection and selected touch backend, confirms live input and validates an actual standard ADB frame before dispatch resumes. This session uses standard ADB for subsequent captures and retains the configured backend for the next session. Binding, permission and cleanup errors prevent fallback. Recovery never accepts an incorrectly sized frame for dispatch. [Offline recovery tests](../../arknights_mower/tests/device_droidcast_recovery_tests.py) cover these cases.

---

## 6. Architectural References

This subsystem implements architectural decisions detailed in the following records:

- [Device Settings Save Scope and Start-and-Test Action](../../.agents/notes/implemented/feature/2026-09-28-device-settings-save-scope-and-start-and-test.md)
- [MuMu Native Back Dispatch and Input Transport Attribution](../../.agents/notes/implemented/bug-fix/2026-09-28-mumu-native-back-dispatch.md)
- [Device Configuration Compatibility & Session Architecture](../../.agents/notes/implemented/architecture/2026-09-26-device-configuration-and-session-architecture.md)
- [Device Screenshot Frame Contract](../../.agents/notes/implemented/architecture/2026-09-26-device-screenshot-frame-contract.md)
- [Bounded Screenshot Storage & Preview](../../.agents/notes/implemented/architecture/2026-09-27-bounded-screenshot-storage-and-preview.md)
- [Unified Owned Resource Shutdown](../../.agents/notes/implemented/architecture/2026-09-27-unified-owned-resource-shutdown.md)
- [macOS MuMu Pro Compatibility](../../.agents/notes/implemented/feature/2026-09-26-mumu-pro-macos-compatibility.md)
- [DroidCast Capture Lifecycle](../../.agents/notes/implemented/feature/2026-09-27-droidcast-capture-lifecycle.md)
- [Linux Genymotion Compatibility](../../.agents/notes/implemented/feature/2026-09-27-linux-genymotion-gmtool-compatibility.md)
- [Linux ReDroid Discovery](../../.agents/notes/implemented/feature/2026-09-27-linux-redroid-docker-discovery.md)
- [Linux Waydroid Discovery](../../.agents/notes/implemented/feature/2026-09-27-linux-waydroid-session-discovery.md)
