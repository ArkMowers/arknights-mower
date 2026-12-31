# Software Update Contract

## GitHub Token

The shared `config/network.json` stores an optional `github_token` beside the global network proxy and GitHub download proxy. Network settings in the instance page and manager edit the same value. Existing callers that omit the token preserve its saved value; submitting an empty string clears it. The file uses the existing atomic private-file writer. Reading or changing these settings and testing their connection require the current Web UI token; writes and tests retain their settings header and follow [Credentialed Web Forwarding](web-access.md#credentialed-web-forwarding).

Network saves serialize the current-value read, optional manager opening-snapshot check and atomic write under one cross-process file lock. An omitted token preserves the latest value read under that lock. Lock acquisition waits at most three seconds; timeout leaves the settings unchanged and the HTTP save reports 409 with a retry message. The instance page submits the token only when it changed, adopts the server's current token when no later local token edit exists, and preserves later edits. The manager disables all network inputs while loading or saving.

With a token, GitHub version checks and file downloads use official HTTPS addresses and bypass both the selected download station and automatic mirror fallback. MAA version checks use GitHub releases directly. The global HTTP/SOCKS proxy still applies. Only exact official GitHub API and file hosts receive the authentication header. Requests removes it when redirected to a different host, including the release asset CDN. Mirror酱 and other services receive no GitHub token. Detached jobs record only the shared network-settings path, never the token. Each HTTP download and authenticated Git fetch reads the current value from that file, so clearing or replacing the setting applies to later requests in an already-started worker. Only Git fetch and Git LFS fetch receive the credential through process-local configuration scoped to `https://github.com/`; npm, pip, local Git commands and the worker's base environment do not receive it. Remotes and global Git settings remain unchanged.

The settings password field links to [GitHub token creation](https://github.com/settings/personal-access-tokens/new). For public downloads, users choose a name and expiration, select Public repositories and add no extra permissions; a classic token without scopes is also sufficient. The connection test checks both the file route and GitHub API authentication, reports invalid or expired tokens, and omits credentials from its result messages. Clearing the token restores the following download-station policy. Focused offline verification is in [`network_settings_tests.py`](../../arknights_mower/tests/network_settings_tests.py) and [`NetworkSettings.test.js`](../../ui/src/components/NetworkSettings.test.js).

<a id="github-file-download-fallback"></a>

## GitHub File Download Fallback

The shared `github_download.request_download` path tries direct GitHub first when the download proxy setting is empty, followed by `https://ghfast.top/`, `https://gh-proxy.com/`, `https://gh-proxy.org/` and `https://edgeone.gh-proxy.org/` in that order. The existing ghfast station remains first. The additional stations use the [GH-Proxy service](https://gh-proxy.com/docs/github-accelerator); the maintained [XIU2 download-source list](https://github.com/XIU2/UserScript/blob/7e93aceb592a613d499ed21b3e9886377e31fba0/GithubEnhanced-High-Speed-Download.user.js) attributes both alternate domains to gh-proxy.com. Connection failures, timeouts and HTTP 403, 429 or 5xx responses advance to the next candidate; other HTTP failures stop immediately. Each candidate is attempted at most once. Failed HTTP responses close before advancing, and the caller owns the successful response. Body-read failures remain the caller's responsibility.

An explicit download proxy uses only that station. GitHub API calls and hosts outside the file-download allowlist retain their original URLs. The settings connection test uses this same download path, reports the selected fallback hostname and allows 105 seconds on the client for five candidates with the existing ten-second connect and read timeouts. These third-party stations are download providers, not an authenticity guarantee; existing per-caller validation remains applicable. Focused offline coverage is in [`network_settings_tests.py`](../../arknights_mower/tests/network_settings_tests.py).

## 1. Command Execution

`Worker.run_command` executes fixed argument lists without a shell. Each command has a monotonic deadline and respects preparation cancellation. POSIX commands own a process group; Windows commands enter a dedicated Job before execution and keep their descendants inside that Job. The installer uses the standard library.

<a id="managed-update-authorization"></a>

### Managed Update Authorization

The manager's per-instance 更新与维护 switch stores one strict boolean, `extra_settings_visible`, in `config/conf.yml`. Managed launches (`MOWER_MANAGED=1`) default to disabled: the switch controls both the instance page's maintenance groups and its update permission. Enabling it at the next launch exposes the groups and permits their operations under the existing token and operation-specific checks. Standalone launches retain their full maintenance and update access regardless of the saved manager choice. AI assistant chat authorization remains independent. Effective update permission is captured once at startup and exposed as `updates_enabled` through `/status` and runtime registrations; this response field is derived, not another saved choice, and remains effective after manager termination.

Legacy `updates_enabled` input is validated as a strict boolean and becomes the saved maintenance choice, overriding the old visibility flag when both are present. Legacy true enables maintenance even when `extra_settings_visible` is absent or false; legacy false disables it even when the visibility flag is true. Without the legacy key, the saved `extra_settings_visible` choice is retained and defaults to false when absent. Reads do not rewrite the file. A subsequent ordinary save writes only the unified field; a manager save also removes the legacy key, and an explicit manager choice can enable maintenance again. Configuration imports and profile operations discard the incoming legacy key and retain the current manager choice.

The local desktop manager edits this choice only after the instance process exits. An instance Web UI token does not grant [global manager access](web-access.md#browser-instance-management) or permission to change this choice. Individual settings and the batch table use the existing stopped-instance checks, captured targets, changed-cell submission and atomic YAML writes. The maintenance column's header checkbox affects only editable rows' drafts, without changing AI authorization or starting an update; Save commits the choices. Legacy full-form echoes of the derived update value remain accepted without storing the retired key. A changed value is rejected.

Disabled instances hide software, resource and MAA update controls and the global update-package drop interface. Their backend rejects software-update, MAA core/resource-update and manual/online resource-install requests with HTTP 403 and `updates_disabled`, before reading uploads or starting workers. Remote resource-version checks are denied; local version reads remain available. Desktop and page-start automatic update checks and installations are suppressed without changing the user's saved automatic-update preferences. Ordinary configuration saves cannot change manager authorization, and configuration backup imports preserve the current instance's authorization instead of adopting the archive's choice.

During a shared software update, the temporary progress service preserves each instance's permission: unauthorized instances can read progress but cannot cancel the update, and their cancellation control is hidden. Authorization controls who can initiate or cancel maintenance from an instance page, not which version an instance uses. The standalone manager's own Mower and MAA maintenance remains available regardless of these per-instance choices, subject to its existing installation validation, stopped-instance requirements and maintenance locks. A manager update or an authorized instance update can replace shared files used by a disabled instance. This boundary does not restrict users who can directly edit host files or launch a separate standalone process.

The native manager also offers online software-update checks, version/restart confirmation, installation status and preparation cancellation through its local bridge. Update admission accepts a registered desktop instance in the current process or a registered manager in its parent process; an unrelated manager does not authorize direct server deployment. Instance Web software updates remain available when 更新与维护 is enabled. Disabled managed instances reject update checks, installation, cancellation, remote selection and package submission; local version reads remain available. The [credentialed forwarding boundary](web-access.md#credentialed-web-forwarding) still applies. With 更新与维护 enabled, managed instances can also check and install MAA core/resource updates and save their update policies; MAA location and connection settings remain manager-owned. Both entry points reuse the same detached installer and restart behavior. The installer can shut down and restore a manager-only launch without a running instance; empty and OCR-only registrations remain rejected. All installation submissions acquire the shared nonblocking manager-maintenance lease, so a manager MAA job and Mower installation cannot terminate each other. An admitted software operation also rejects a new manager MAA job; callers retry explicitly after completion.

## 2. Global Update Drop

`GlobalUpdateDrop` excludes local upload targets, editable controls, draggable elements and elements marked `data-no-update-drop`, including their descendants. The Scheduling Plan facility layout carries one marker covering every card, background and gap, including fixed facilities and cards locked during import. The marker does not cover the surrounding page or the editing section below the layout. Entering or hovering over an excluded target clears the update drag hint, including when a local handler consumes the event. Other page regions accept update packages through the existing confirmation flow.

[Facility layout drop boundary](../../.agents/notes/archived/simplification/2026-10-06-facility-layout-drop-boundary.md) records the decision and focused verification.

## 3. Subsystem Invariants

- <a id="cleanup-contention-isolation"></a>**Cleanup Contention Isolation**: The [backup cleanup boundary](#16-backup-cleanup-contention) distinguishes routine lock contention from failed maintenance and preserves pending records.
- <a id="local-update-cache"></a>**Local Update Cache**: Software update coordination, uploads, downloaded packages and job workspaces reside under shared `@app/tmp/updates/`, with installation identity isolation; package-inspection temporary directories use the same tree instead of system cache or temporary directories.

- <a id="elevated-windows-desktop-launch"></a><a id="windows-desktop-launch-permissions"></a>**Windows Desktop Launch Permissions**: Both packaged Windows desktop executables inherit the launcher's permissions without requesting elevation; manager-launched instances inherit the manager's token through ordinary process creation.

- <a id="cross-channel-upgrade-selection"></a>**Cross-Channel Upgrade Selection**: Installed development and beta channels admit newer installable releases from more stable channels, preserve the selected channel and use only a verified OTA from the exact installed version to the selected target.

- <a id="template-glyph-coverage"></a>**Template Glyph Coverage**: Resource generation requires a real glyph for each rendered character and preserves the calibrated glyphs already present in its subsets. Missing source coverage stops generation before either subset file changes. Expansion verifies actual character maps, uses only the matching game font, and preserves existing glyphs and metrics.

- <a id="maa-resource-platform-parity"></a>**MAA Resource Platform Parity**: Installed MAA on Windows, macOS and Linux exposes independent resource checks and updates; installation preserves core and Python files, rejects active MAA use, and retains resource rollback copies.
- <a id="release-artifact-scope"></a>**Release Artifact Scope**: Future release builds exclude macOS x64; OTA publication targets only Windows x64 and Android ARM64, including Nightly, and rejects unsafe Android runtime paths without publishing a new channel index.

- <a id="shared-skill-data-packaging"></a>**Shared Skill Data Packaging**: Application archives contain the backend-owned building-skill catalog independently of frontend sources or build output; both backend consumers and the frontend share that catalog, while resource packages retain their historical entry path for existing clients.
- <a id="online-channel-targets"></a>**Online Channel Targets**: Ordinary online checks follow the selected channel target whenever it differs from the installed version, without classifying an upgrade or downgrade. Only explicit historical-version selection and offline package inspection retain rollback confirmation.
- <a id="owned-command-completion"></a>**Owned Command Completion**: Windows update commands own their descendants before execution and verify tree completion within a finite budget before releasing the temporary checkout; cancellation preserves other application instances.
- <a id="complete-registration-scan"></a>**Complete Registration Scan**: Strict registration scans retry unreadable files within one shared monotonic budget, preserve unverified registrations and raise `InstanceScanError` when that budget expires instead of returning an incomplete snapshot. That error's `details` holds one entry per unreadable path shaped `{path, kind, errno, winerror, size, error}`, while `str(exc)` quotes only the first entry plus a likely-cause hint. `kind="directory"` means the `instances` directory itself could not be listed, and `size` is then always `None`.
- <a id="facility-update-drop-isolation"></a>**Facility Update Drop Isolation**: The Scheduling Plan facility layout, including every card, background and gap, suppresses and clears global update drag hints without intercepting facility sorting; other page regions retain update-package drops.

<a id="idle-only-automatic-updates"></a>
### Idle-Only Automatic Updates

Automatic software checks with installation enabled submit work only while every registered instance of the installation is ready and explicitly idle in a heartbeat no older than five seconds. An instance is idle when its task worker is stopped or its scheduler is sleeping, with startup actions, automatic recovery, MAA use, connection tests, performance tests, update maintenance, chat turns and recycling reports inactive. Authenticated device discovery, connection checks and explicit instance starts remain busy until their synchronous request returns, including cancellation and failure. Unknown or stale instance state defers automatic installation. Explicit manual updates retain their existing admission and restart behavior.

Entering idle publishes the new observation and requests the existing coalesced automatic check. Work deferred during a busy period resumes on that observation without a new timer. Submission rechecks idle after preflight; the detached installer rechecks before sending any shutdown requests. If an instance becomes busy during preparation, that attempt is cancelled without stopping applications, and its next idle transition permits a fresh check.

Automatic shutdown requests also require the receiving instance's current idle verdict. A running task worker handles the request inside its scheduler sleep and exits before waking the device or dispatching another task; the launcher waits for that exit instead of stopping active work. The installer first waits for every instance to exit, then requests manager and shared OCR shutdown. Existing OCR processes remain available to an instance that starts work after the final idle snapshot; an instance-exit timeout sends no OCR shutdown request. Both shutdown stages share the existing 90-second budget. An exhausted budget retains the existing failed-installation recovery behavior. Pending task state is saved through the existing shutdown path.

### Active Trade Orders During Manual Installation

The installer checks for active trade orders after preparing a manual update. A future appointment alone does not delay shutdown. With multiple instances, an active order and a target that supports rolling updates, the installer hands off each instance separately.

1. Prepare a runnable copy of the target in the [update cache](#15-update-cache-storage). Use a separate Python environment when source dependencies change.
2. Ask each instance to stop. Each instance rechecks its order before stopping and can finish collection and original-roster restoration. As soon as the process exits and releases its configuration space, start its replacement from the copy. A previously running instance can resume tasks while others finish their orders.
3. After the last old instance exits, close the manager and the old OCR processes. Verify the replacements, switch the installation and restore the manager. The replacements continue running from the copy.

The initiating installer and the target must both support [rolling updates](../../.agents/notes/implemented/architecture/2026-12-21-rolling-instance-updates.md). With a single instance or an older target, this installer keeps all instances running until their orders finish and then restarts them together. Automatic installation still requires every instance to be idle.

Users can cancel before shutdown begins. During an order wait, the software update panel offers 强制重启更新. Confirmation applies only to the current job and skips the order check for remaining old instances. It can interrupt collection or roster restoration. The separate permission to overwrite local source changes remains unchanged.

The installer allows up to 15 minutes for orders and reserves the ordinary 90-second shutdown budget for process exit. Before stopping its tasks, each old instance claims its shutdown request under the submission lock. On failure the installer withdraws unclaimed requests under the same lock. It waits for instances that claimed a request to exit and release their configuration spaces, stops this job's replacements and restores released instances. If a replacement cannot exit safely, the installer retains its files and reports the recovery failure. A separate [restart rule](base-scheduler.md#run-order-confirmation-restart) covers an interruption during the Grandet confirmation wait.

<a id="scheduled-start-handoff"></a>
### Scheduled Start Handoff

Before the desktop instance exits for software installation, it saves any pending scheduled start in the update job directory, keyed by its configuration space. Saving the reservation and beginning shutdown share the lock used to schedule, cancel or explicitly stop it. Requests arriving after shutdown begins are rejected. The replacement checks the job and configuration generation and restores the original timestamp and start mode before serving HTTP requests. A restored timer keeps its original timestamp and waits for startup maintenance to finish, including the period before any resource installation job registers. It normally waits for software installation to finish as well. During a rolling update, a replacement belonging to that job can honor a due reservation while other instances finish their orders. Restoring a reservation leaves a stopped task worker stopped until the reservation is due. Normal application closure and manager Stop do not create a handoff.

Cancelling or replacing the reservation, stopping tasks explicitly, or starting tasks successfully disarms the current timer. If the handoff file cannot be removed, a separate cancellation record invalidates that reservation's identifier. It does not prevent a later reservation with a different identifier from being transferred by the same update job. If neither write nor removal succeeds, cancellation and replacement requests report the persistence failure, and an already started task retains its successful start result.

An accepted explicit Stop records the stop intent and cancels the reservation before releasing the reservation lock. A worker returning from planned maintenance cannot create a resume reservation after that intent. For the same update job, a Stop still blocks immediate task resumption from the earlier running snapshot. The replacement restores a valid reservation only if it was accepted after that Stop, using monotonic order values captured when each action was accepted. A legacy Stop without an order value cannot establish that a reservation is newer. Explicitly cancelling a pending reservation also suppresses immediate resumption from that job’s earlier running snapshot. A later reservation can still be restored. An absent update owner file permits ordinary cancellation. If an existing owner file cannot be read or decoded, cancellation returns HTTP 503 and leaves the timer armed for a later retry. A valid handoff takes precedence over the earlier running snapshot: an instance that began planned downtime during shutdown still waits until its original resume time. If starting at the due time raises an exception, the timer is disarmed and the handoff is invalidated before the failure is logged. An installation or maintenance wait can defer the start, but an exception during the start does not request a retry.

A native host that accepts update restarts records acceptance for the specific update job before replying. A confirmed rejection invalidates the transfer and keeps the old timer. While the host decision is unknown, the old instance keeps the original deadline and disarms its timer. An accepted cancellation invalidates the transfer. Confirmed withdrawal rearms any remaining reservation at its original deadline; acceptance leaves execution to the replacement.

If the handoff cannot be written, the old instance keeps the reservation and does not acknowledge shutdown. The installer retains its existing timeout and recovery behavior. [Scheduled start tests](../../arknights_mower/tests/scheduled_start_tests.py) verify the deadline, start mode, cancellation and isolation.

Focused offline coverage is in [`software_auto_update_tests.py`](../../arknights_mower/tests/software_auto_update_tests.py), [`update_runtime_tests.py`](../../arknights_mower/tests/update_runtime_tests.py), [`idle_scene_watchdog_tests.py`](../../arknights_mower/tests/idle_scene_watchdog_tests.py) and [`desktop_lifecycle_tests.py`](../../arknights_mower/tests/desktop_lifecycle_tests.py).

## 4. Registration Scan Boundary

`update_runtime.instances` returns a complete live-registration snapshot in strict mode. Its default five-second retry budget covers the entire scan. A zero timeout performs one attempt and reports unreadable registrations immediately. `strict=False` explicitly permits best-effort results. Read failures never establish process termination or authorize deletion of an unverified registration.

On Windows, macOS and Linux, registrations and manager startup reservations record the operating system's process creation time when available. Linux also records the boot ID because its process creation time is relative to boot. The manager, update worker and single-instance process control treat a PID with a different recorded creation time or boot ID as belonging to a different process. On Windows, a different executable name in the system snapshot can also establish PID reuse for a legacy record or an inaccessible creation time. When the available information does not establish reuse, the existing liveness check still applies. A live registered process can remain in shutdown after its HTTP listener closes.

The registration scan excludes records whose PID has been reused. It preserves the on-disk registration and shutdown request in this case because a supervised replacement can use the same launch ID. The manager can show the exited instance as stopped when it has no other live record or reservation. [Registration tests](../../arknights_mower/tests/update_runtime_tests.py) exercise the manager's stopping state, legacy records, process identity changes during update shutdown and missing process information.

`RuntimeRegistration` publishes a snapshot of its in-memory record under a per-instance lock. Registration writes flush and sync the temporary file before atomic replacement. POSIX also syncs the containing directory. Failed heartbeat publication emits an error through the application logger and retries on the next heartbeat. Configured file and interface handlers receive the error even without console output. Atomic publication preserves a complete previous record when preparation or replacement fails.

Closing marks the registration closed, waits up to six seconds for in-flight publication and removes the registration while further publication is excluded. A publication timeout preserves the registration for another cleanup attempt. A closed registration never starts another publication. On Windows, concurrent readers can temporarily block deletion. The process retries access or sharing errors (WinError 5 or 32) for up to five seconds per registration or shutdown request file. If cleanup fails, the process keeps its exit handler for another attempt.

On Windows, [registration heartbeats](../../.agents/notes/implemented/architecture/2026-12-30-registration-heartbeats.md) use session-local shared memory for unchanged observations from a ready instance, manager or shared OCR process. The publisher samples state every second. It checks both the current state and the registration file against the last successful publication, preserving JSON types. Explicit publications, instance startup, state changes and missing or altered files still use the synchronized file writer. When the mapping cannot be created or updated, file heartbeats continue. POSIX keeps the file path for each heartbeat.

After checking the process identity, `instances` reads a pair of timestamps from the mapping for the complete saved snapshot, including its original timestamp. Only two equal positive values can replace the file timestamp in the returned record. A missing, unreadable or inconsistent mapping leaves the saved observation in place. A new publication and close release the previous mapping. Readers in another session and older versions may see an older observation and defer an [automatic installation](#idle-only-automatic-updates). The five-second freshness limit still applies.

[Restart readiness scan budget](../../.agents/notes/archived/testing/2026-10-06-restart-readiness-scan-budget.md) records the focused test correction.

## 5. Failure Boundary

Cancellation and timeout terminate only the owned command tree. Successful root-process completion also requires the Job to become empty. Cleanup failure remains an error; it never establishes successful installation or permits stopping unrelated instances.

Before replacing program files, the update worker waits for registered processes using the old version to exit. For an instance with registered supervision information, it also checks that both the supervisor and instance child have released their configuration-space locks within the same 90-second shutdown budget. If the update fails and rollback can proceed, the worker checks each stopped application's applicable locks once before restarting it. The failure message reports how many applications were skipped because the worker could not confirm release of their locks.

[Command tree cleanup](../../.agents/notes/implemented/bug-fix/2026-10-02-update-command-tree-cleanup.md) records implementation and focused verification.

<a id="source-dependency-environments"></a>

### Source Dependency Environments

Source updates retain and rebuild an owned project virtual environment with pip when dependency changes require it. Other environments receive in-place dependency installation, which adds or updates target requirements without removing retired distributions. Its rollback reinstalls the original requirements and does not restore the complete shared environment. Source jobs run the detached installer copied from the initiating version; changes in the target checkout do not replace that running installer. The [OCR dependency migration procedure](../cookbook/source-dependency-migration.md) covers replacement environments, conflicting OpenCV distributions and recovery when adopting RapidOCR 3.10 and PP-OCRv6 tiny.

<a id="6-nightly-version-direction"></a>

## 6. Online Channel Targets

Ordinary online checks compare the installed version with the selected channel target for equality only. A different target displays “可更新” with a “下载并安装” action, even when its semantic version is lower or Nightly publication history is absent. Source deployments compare the installed commit with the selected target commit. Neither path classifies update direction or requests a GitHub commit comparison. The `downgrade` response field remains `false` for compatibility.

Automatic updates follow the same target when enabled and do not reinstall an identical version. [Cross-channel upgrades](#11-cross-channel-upgrades) govern channel selection and newer public-release admission. OTA selection still requires an asset from the exact installed version to the chosen target, with the existing full-package fallback.

Explicit historical Release selection and offline package inspection retain their rollback confirmation. Offline Nightly packages with unknown SHA ordering remain network-free and require confirmation. The authenticated update endpoints retain their token and update-header checks under [Credentialed Web Forwarding](web-access.md#credentialed-web-forwarding).

The [archived Nightly direction decision](../../.agents/notes/archived/bug-fix/2026-10-07-nightly-direction-evidence.md) preserves the superseded publication-time and commit-ancestry approach.

## 7. MAA Resource Updates

The instance page places MAA core and resource update controls together in 网络与更新, immediately after the Mower resource updater. `MaaUpdates` owns their checks, policies and progress; `MaaBasic` retains connection and game-theme settings. Update permission applies independently of manager ownership of the device configuration.

`/maa-resource-update/info` reports support for installed MAA on Windows, macOS and Linux. `MaaUpdates` displays its independent resource controls from that response. `/maa-resource-update/check` uses the selected GitHub or Mirror酱 source; `/maa-resource-update/start` follows the [MAA update admission policy](maa-integration.md#29-independent-update-policies), including unknown local versions. Both resource and core updates share the maintenance lock and reject active MAA use.

`install_maa_resource_update` stages an incremental resource merge, preserves core and Python files, and replaces only `resource`. The previous resource tree remains in the installation's `.old/resource`; failed replacement or version verification restores the original tree and previous backup. A merged resource tree must satisfy the installed package's file list before replacement. Core updates follow the [MAA package validation and backup boundary](#17-maa-package-validation-and-backups).

The update worker follows the [MAA runtime activation boundary](maa-runtime.md#3-explicit-update-completion) after installation.

[Windows MAA resource updates](../../.agents/notes/archived/bug-fix/2026-10-08-windows-maa-resource-update.md) records the platform correction and focused verification.

## 7. Resource Template Fonts

`auto_get_res_new.py` prepares room-name glyphs before the three operator models load fonts. `build_default_model` prepares mastery name and skill glyphs before rendering. Complete originals and licenses reside in MowerFonts under `fonts/`. Resource builds pass that checkout through `MOWERFONTS_DIR`; local generation without the variable uses `ArknightsGameResource/fonts`. Source fonts remain outside runtime and resource packages. A complete subset needs no source file. Missing source files or glyphs stop generation before font or charset mutation. Full game fonts and fontTools are generation dependencies; runtime continues loading compressed models.

[Automatic resource font expansion](../../.agents/notes/archived/bug-fix/2026-10-09-resource-font-expansion.md) records the decision and focused verification.

## 9. Shared Resource Revisions

Resource update checks accept a different compatible content hash on the same date when source timestamps are equal, missing or incomparable. Hashes identify content and are never sorted to infer release order. Earlier resource dates and comparable older timestamps remain rejected; identical content reports no update.

The immutable resource installer records `builtin_version` in the shared `index.json` alongside the ordered accepted packages. Same-day revisions follow installation order only while that baseline matches the current builtin resource version. A software update that changes builtin resources clears this precedence implicitly through the version mismatch, so an older same-day cache cannot replace the new builtin set. Legacy indexes without a baseline retain conservative selection until another resource installation records one. Installation failures restore both the prior package list and baseline; running instances switch complete generations only at existing task boundaries.

[Verified Resource OTA](../../.agents/notes/implemented/architecture/2026-10-09-resource-ota.md) records installer reuse and verification for full packages and same-day OTA revisions.

## 10. Published Artifact Scope

Release builds produce Windows x64, Linux x64/ARM64, macOS ARM64 and Android ARM64 full packages. MowerRelease generates OTA packages only for Windows x64 and Android ARM64, for public releases and Nightly. Linux and macOS updates use full packages. Runtime filenames use canonical relative POSIX paths; Debian multiarch colons remain valid, while traversal, drive prefixes, duplicate entries and host data files remain invalid. OTA validation errors prevent channel index publication.

[OTA release target scope](../../.agents/notes/implemented/simplification/2026-10-09-ota-release-target-scope.md) records focused verification.

## 11. Cross-Channel Upgrades

Installed development checks compare the development, beta and stable indexes. Beta checks compare beta and stable; stable checks read only stable. A more stable channel replaces the selected target only when its semantic version is higher and its full package passes platform, official-URL and SHA-256 metadata validation. Missing, unavailable or incompatible optional indexes preserve the primary channel result. The selected channel remains unchanged after installation, so later eligible Nightly builds remain discoverable. Source development deployments continue following their selected Git branch.

Channel indexes retain their schema and channel-specific targets. Full and OTA assets come from the selected target's same index. OTA requires the exact installed source version; absence or reconstruction failure falls back to that target's full package. MowerRelease reserves recent Nightly sources for beta targets, and recent beta and Nightly sources for stable targets, with independent bounded quotas and platform filtering. Ordinary checks follow the selected target under [online channel selection](#6-online-channel-targets).

[Cross-channel OTA upgrades](../../.agents/notes/implemented/bug-fix/2026-10-09-cross-channel-ota-upgrades.md) records the decision and focused verification.

## 12. Shared Building-Skill Data

`arknights_mower/data/building_skill.json` is the sole committed building-skill catalog. Dormitory classification and building-skill unlocks read it through `resource_pkg_path`; the frontend imports the same catalog for its bundled fallback. The HTTP filename `/basement_skill/skill.json` remains unchanged. Android and desktop packaging collect the catalog with the backend data directory, and Android publication requires a nonempty catalog.

Resource packages retain `ui/src/pages/basement_skill/skill.json` as their historical archive entry. `write_building_skill_data` serializes the catalog once and writes identical bytes to the shared source and an ignored compatibility export used by the existing resource publisher. The compatibility export is not an application packaging input. `resource_pkg_path` maps the shared catalog request to that entry only when a resource package is selected; a missing entry in a selected package never permits mixing in bundled data. Resource validation, content hashing and existing clients retain their archive contract.

For content hashing, `package_file_paths` collects the shared source when the compatibility export is absent. `content_hash` uses the historical archive name for that catalog's ordering, path digest and text normalization. Clean checkouts and generated resource packages with identical data therefore share the same resource version on LF and CRLF checkouts, without writing a compatibility file during validation.

[Shared building-skill data](../../.agents/notes/implemented/simplification/2026-10-09-shared-building-skill-data.md) records the boundary and verification.

OTA starting-file reads follow the [bundled reconstruction contract](resource-update.md#1-resource-ota).

## 13. Temporary Update Progress Service

`ProgressServers` reuses registered instance ports and credentials while the application is replaced. Rolling updates leave these ports to the replacements. Its POST handler reads supported request bodies within the existing 1024-byte limit and five-second socket timeout before returning a rejection, preventing unread POST data from aborting the response on Windows. Invalid credentials, missing update permission or invalid update headers retain HTTP 403 precedence; an authenticated unknown path returns HTTP 404. Only an authorized cancellation request with a valid body reaches `cancel_update`; body-reading failures retain the applicable rejection or return HTTP 400. Closing the service releases its registered ports for the restarted application.

<a id="14-windows-desktop-elevation"></a>

## 14. Windows Desktop Launch Permissions

The Windows package embeds `asInvoker` with `uiAccess=false` in both `mower.exe` and `多开管理器.exe`. A standard Windows account can launch either executable without administrator credentials or a UAC elevation request. The manager starts instances through ordinary `Popen`, so they inherit its token. Desktop children, maintenance workers and restarts retain their parent's permissions. A user can explicitly choose Run as administrator when needed and authorized; Mower does not automatically request elevation on failure.

Desktop startup does not generate launch shortcuts or batch scripts. Users who need elevated permissions can right-click the installed EXE and choose Run as administrator; only that explicit action requests elevation. Existing user-side shortcuts are left untouched and are no longer refreshed after moving the installation.

The existing single-manager reuse rule still applies. To replace an already running standard-permission manager with an elevated one, exit that manager before launching the manager EXE with Run as administrator.

The release workflow verifies both built executable manifests before creating the archive. Source deployments inherit the Python process permissions. Windows retains the portable installation and data layout: standard accounts require write access to the installation for software updates and to the configured data and MAA directories for their writes. `MOWER_DATA_DIR` redirects application data but does not make a protected installation writable. Permission failures remain subject to Windows file ACLs and emulator access restrictions. Portable software updates prepare replacement files and rollback copies inside the installation, requiring no parent-directory writes. macOS `.app` replacement still requires its parent directory to be writable.

The explicit `--repair-permissions` launcher entry runs before configuration, logging or GUI imports. It previews the selected directory trees by default. Windows must resolve the selected SID to a user account before preview or application. `--apply` grants Modify access to that account and preserves existing ACL entries and file content. It does not take ownership, remove explicit deny rules or request elevation. Symbolic links, junctions, other reparse points, hard links and entire disk/user roots are rejected before applying changes. Repair is bounded to 100,000 entries and 120 seconds; a partial failure names the affected path and keeps grants already completed. Existing denied files require an account with ACL-editing rights; running Mower with elevation does not silently trigger repair. The [Windows permission recovery procedure](../cookbook/packaging.md#windows-permission-recovery) explains account selection and ordinary-permission verification.

Software update preferences report permission denial and preserve the existing file. Configuration and Scheduling Plan loading create defaults only for missing files. GUI saves retain unreadable existing preferences. Configuration initialization creates missing parent directories for a newly configured data directory.

An already elevated old package and its updater remain elevated until they exit. Users without administrator credentials can install the new full package in a writable directory and launch it directly; changing Python sources alone does not replace the manifest in an old executable.

[Windows desktop launcher permissions](../../.agents/notes/implemented/feature/2026-10-16-windows-desktop-launcher-permissions.md) records the startup decision and verification limits.

## 15. Update Cache Storage

`update_runtime.state_dir` resolves `@app/tmp/updates/<installation-hash>/` with `space=""`. All instances using the same installation and data root share update coordination; separate installations retain separate directories. Uploaded previews, downloaded packages, detached runners, source preparation and update logs inherit this directory through the existing job workspace. DMG package inspection creates and removes its temporary mount workspace directly under `@app/tmp/updates/`. Final portable-package preparation and rollback copies use `.mower-new-<job>` and `.mower-backup-<job>` inside the installation so renames stay on its filesystem; signed macOS bundles retain sibling preparation. Cleanup recognizes both the current and legacy backup locations, subject to recorded identity checks. MAA has [separate runtime storage](maa-runtime.md#4-runtime-file-storage).

A rolling update retains its runnable copy under `jobs/<job-id>/rolling/` while instances use it. The copy shares the original installation's configuration, update state and manager identity. A later successful update removes an earlier copy only after checking its installation, job, directory identity and live registrations.

Other Mower scratch files use shared `@app/tmp/work/`: configuration archive/database work, feedback packaging, device-command output, downloaded device helpers and JPEG mappings. These callers do not change the process-wide system temporary-directory setting. Explicit configuration paths, external installation resources and host-wide device recovery records retain their own owners; this is not a guarantee that Mower never reads or writes outside its data directory.

Persistent update preferences use the shared data root's
`config/software-update/<namespace>.json` with `space=""`. The namespace is a
SHA-256-derived key of the resolved update state directory, retaining installation
and data-root separation while all its instances share the settings. This file
stores channel, background mode, automatic checks and updates, source branch,
source remote and remote history. Background restart defaults to disabled when
the preference is absent; an explicitly saved choice remains effective. On first
read, an absent destination receives
the former update-cache `settings.json` under a migration lock. An existing
destination wins; migration errors propagate without overwriting the source.
Update coordination, downloads and temporary workspaces remain in the cache.

`tmp/` sits beside `config/` and `logs/` in the Mower data root. `MOWER_DATA_DIR` redirects this root; macOS frozen applications use their writable application data root rather than the signed `.app` bundle. Resource packages and MAA storage retain their existing contracts. Update rollback backups retain their existing locations and verification lifecycle.

[Local software update cache](../../.agents/notes/implemented/simplification/2026-10-12-local-software-update-cache.md) records the simplification and focused verification.

## 16. Backup Cleanup Contention

Startup instances and verified update workers share the existing nonblocking `backup-cleanup/submission.lock`. `submission_lock` raises `LockBusyError`, a `ValueError` subtype, only for native lock-contention errors. Other acquisition failures retain their original `OSError`; update submission preserves its existing busy message and exception compatibility.

`retry_backup_cleanup` treats a busy lock during acquisition as a completed skipped attempt, without warnings, tracebacks, waiting or record mutation. The lock owner continues cleanup; pending `cleanup.json` records remain available for subsequent startup attempts. Other acquisition failures and cleanup failures retain application logger or detached updater diagnostics. Successful acquisition retains verified-restart, permitted-path and recorded-file-identity checks, with lock release on completion or error. The lock file remains in place.

[Backup cleanup contention](../../.agents/notes/implemented/bug-fix/2026-10-12-backup-cleanup-contention.md) records the decision and focused verification.

## 17. MAA Package Validation and Backups

Windows MAA installations use the client's `filelist.txt` resource-presence check when that file exists. Each listed non-DLL, non-EXE and non-Python file must exist; old packages without a list retain compatibility. Unreadable, malformed or oversized lists fail validation. A damaged Windows installation or `pending-update-failure.txt` requests a full package without submitting an installed version, permitting repair at the same version through GitHub or Mirror酱. An OTA response cannot repair that installation. Full extraction, OTA merging and resource merging validate their resulting files before switching the installation. OTA processing retains both `removelist.txt` and `changes.json.deleted` semantics.

Desktop core replacement stages the complete installation in Mower data, then replaces entries inside the existing MAA directory and retains its predecessor in `<MAA>/.old`. If this process's Mower data root or MAA runtime storage is inside the installation, the updater retains its enclosing top-level entry in place. Core updates reject storage that is the installation itself or is under `Python`, `resource` or an internal backup directory. OTA preparation excludes `.old`, retained `.mower-previous-*` backups and the entries kept for Mower storage. Core update packages that target a protected entry are rejected before switching the installation.

Desktop resource replacement uses `<MAA>/.old/resource` and rejects Mower storage inside either resource tree it replaces. Failed switching removes partial replacement entries and restores the prior installation and prior backup. If rollback itself fails, the installer retains the Mower-owned workspace and identifies its location in the error. Successful tasks retire backups only through the [runtime ownership and occupancy checks](maa-runtime.md#2-reload-and-failure-boundary) and retain a backup containing Mower storage. Legacy desktop sibling `maa.old` and `resource.old` directories are preserved and receive no new automatic cleanup. Android retains the host's existing component backup and `resource.old` layout, cleanup hook and service restart.

Mower installs its staged package itself without launching `MAA.Updater.exe`. It shares the Windows client's installation mutex protocol, resource validation and repair selection, and `.old` backup location. The [parity tests](../../arknights_mower/tests/maa_update_parity_tests.py) cover damaged installations, same-version repairs, backup restoration and occupied-client admission.

## Shared OCR Update Lifecycle

Update shutdown waits for the coordinator and model worker registrations described by [Independent Shared OCR](recognition.md#independent-shared-ocr), as it does for the other registered processes, and verifies release of the model lifetime lock before replacing files. The worker registers before it acquires that lock or constructs the model and keeps the registration until process exit, so update shutdown still sees a surviving model if its coordinator exits before the shutdown snapshot. A model blocked in a native call keeps the update pending within its existing shutdown budget; an exhausted budget rejects installation.

Restart and rollback relaunch only the saved applications. Instances start OCR on demand. Coordinator and worker registrations take the submission lock. During an update or process-control job, only processes with the matching restart identity can register, with one exception during rolling updates.

While old instances finish orders, they may still start or recycle their own OCR processes. New instances use a separate OCR service associated with their running copy. After the last old instance exits, the installer closes old-version admission under the submission lock and scans again for late old OCR registrations. Shutdown includes those processes and leaves the new service running.

A coordinator that cannot register retries within the request's remaining time budget. If the budget expires first, the request fails. The client never replays a sent request.

OCR registrations disable optional backup cleanup so these processes do not load application image or logging dependencies for maintenance.

The coordinator uses the same Windows deletion retry policy for its endpoint file. If the coordinator fails, the shared OCR entry point logs the traceback to the service log and exits with status 1. A desktop update can then observe process exit without waiting for someone to dismiss an exception dialog. The installer still verifies process exit and model lock release.
