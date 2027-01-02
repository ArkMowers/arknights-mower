# Desktop Window

The desktop entry in [`webview_ui.py`](../../webview_ui.py) owns window creation, startup mode and saved size. [`WindowShellBridge`](../../arknights_mower/utils/window_shell.py) connects the shared Vue title bar to WinForms, Cocoa, GTK or Qt. The ordinary browser page has no desktop title bar.

## Initial window on Windows

A foreground launch prepares the window child while the parent loads the HTTP server. The Windows supervisor owns the startup deadline. The child waits for a parent command or a closed pipe. After the server and instance registration are ready, the parent sends the first command over the child's private pipe to allow native navigation or browser fallback. Only then can other callers use the window channel. If startup fails or shutdown is already underway when the parent would open the window, desktop shutdown closes the prepared child and its channel. A background instance creates its window on request.

## Backend selection and capabilities

The entry selects the pywebview backend before choosing frameless behavior. WinForms keeps its existing Win32 input and DPI handling. Cocoa, GTK and Qt install native input handlers after the native window exists; bridge readiness waits for that installation. Unknown backends retain native window decorations.

The bridge reports whether the title bar is enabled, whether movement uses the JavaScript bridge or native input, and whether resizing uses HTML grips or native edges. The frontend uses those capabilities instead of inferring behavior from the operating-system name. Protocol-v1 bridges without capabilities retain their existing frontend behavior.

WinForms requests DWM rounded corners and the system border color only on Windows build 22000 or later. Earlier builds retain their normal compositor rendering without requesting unsupported attributes. A rejected optional attribute on a supported build does not prevent window setup.

Cocoa keeps the system red, yellow and green window buttons, including native hover and zoom/fullscreen behavior. Their native size and spacing are preserved, with the native titlebar container inset from the left and aligned with the content in the shared 36-point title bar; resize and move notifications reapply that placement after AppKit finishes its layout pass. The Vue title bar reserves space on the left and omits duplicate HTML controls when the bridge reports native controls. In that mode, the title bar compensates for page zoom so its height and native-button reservation retain their logical size. GTK and Qt keep neutral minimize, maximize and close glyphs in their custom title bar; Linux desktop themes do not share one traffic-light convention. These HTML controls do not inherit the window manager's theme or configured button order.

Managed instance windows close directly and leave the instance running under the multi-instance manager. They do not offer a separate tray or apply the standalone close preference. The manager remains responsible for reopening the window or stopping the instance.

For standalone windows, Cocoa's native close request opens the same frontend close choice as an HTML close button. Cancelling or deferring that choice keeps the window and normal-size tracking active. A confirmed close or supervisor exit proceeds directly. Native requests received before the page is ready wait until the frontend installs its close listener and confirms readiness. The listener acknowledges each delivered close event synchronously; a missing listener after page reload or a failed dispatch retains the request for the next readiness confirmation or native close request, without polling. Closing the window prevents further delivery.

## Modal window access

Modal masks and their content wrappers start below the active shared title bar.
Dragging, double-click maximization and window controls remain available while a
modal is open. The reserved height follows page zoom; Cocoa's native-control mode
keeps its existing inverse-zoom compensation. Ordinary browser pages retain
full-viewport modal masks. Modal panels fit the remaining viewport height.

The startup version-update notice also closes through Escape or a mask click.
All dismissal controls acknowledge the displayed version through the existing
update-notice store. Dismissal hides the notice immediately; a failed
acknowledgement is logged without blocking access to the page. If confirmation
was not saved, a later startup can display the notice again.

## WebView2 response observation

The desktop entry and offline preview register
[`configure_response_observation`](../../arknights_mower/utils/webview_response.py)
before starting pywebview. Its blocking `initialized` callback installs an
EdgeChromium adapter after GUI selection and before native window creation.
Other renderers retain their existing implementation.

The adapter targets the pinned pywebview 6.2.1 backend. That backend subscribes to
`WebResourceResponseReceived` during initialization even without Python response
consumers. The adapter removes that subscription before the initial URL or HTML
navigation when `window.events.response_received` is empty. Request observation,
request-header changes, navigation, JavaScript bridging and downloads retain the
upstream implementation. Screenshot requests retain their existing XHR transport
and Blob URL cleanup.

The response event forwards the existing event operations and synchronizes
consumer additions and removals on the GUI thread. A registration completed
before a new request enables observation for that response. GUI dispatch waits
at most three seconds; failure undoes the handler change and raises an error,
and a timed-out pending update is cancelled. A consumer added during an already
in-flight request is not guaranteed that response, and no response is replayed.
The adapter also checks consumers after blocking `request_sent` handlers return.
Removing the last consumer disables native observation without requiring another
request. Mower currently registers no response consumers.
Adding one deliberately enables the native path associated with accumulation;
such a change requires renewed memory validation.

Each native window tracks its own subscription. Recreated GUI processes install
the adapter again; multiple windows in one process reuse the class adapter with
separate consumer state. Dependency-pin tests require review when pywebview is
upgraded. Recheck the upstream initialization, URL/HTML loading and request
callbacks, remove the adapter if upstream fixes the subscription, and repeat
native memory and window-function acceptance before changing that pin. The
adapter relies on those version-specific internals, not a general pywebview API.

## Native input ownership

For Cocoa, GTK and Qt, Vue sends a bounded viewport snapshot containing the draggable title-bar rectangles and any HTML resize grips. Control buttons and page content remain outside those rectangles. Invalid snapshots clear earlier regions; a snapshot for a different viewport size cannot capture input while layout is changing. Corners and resize edges take precedence over dragging.

Native handlers use the original input event on the GUI thread. GTK preserves the input device, button, root coordinates and timestamp; Qt requests system movement and resizing; Cocoa hands dragging to NSWindow and retains its native resizable edges. A double click on the title bar toggles maximization. Native input does not also trigger the JavaScript drag or maximize handler.

GUI dispatch has a finite wait. Timed-out pending user operations are cancelled. Closing the window unregisters native handlers; cleanup already queued on an unavailable GUI thread remains eligible to run when that thread resumes. Native state callbacks signal one background publisher rather than evaluating JavaScript synchronously on the GUI thread.

Cocoa releases its input monitor and observers on the native GUI thread before the window closes. After a macOS GUI helper completes normally, its target finalizers and command and logging channels finish cleanup before the helper process exits. A pywebview response still waiting for a destroyed page cannot retain that completed helper process.

## State and normal window size

Maximization and restoration use each backend's native operations. Cocoa maximization uses the current screen's visible frame and retains the earlier normal frame; ordinary maximization does not enter fullscreen. GTK explicitly unmaximizes, and Qt restores its normal state. A native fullscreen window is treated as maximized, and restoration exits fullscreen.

WinForms preserves the WebView's drawable size while minimized. The client area for the minimized icon does not become the page viewport, so restoration does not expose a page compressed into the top left corner while the renderer resumes. Native minimize notifications still reach pywebview, and restoration uses normal native layout.

Native state is authoritative for button state and size persistence. Startup, closing, minimized and maximized resize samples do not replace normal dimensions. When a native query fails, the cached state remains available for display but cannot authorize size or mode persistence. A maximized startup first appears maximized: GTK and Qt receive the mode at creation; WinForms and Cocoa stay hidden until normal-frame calibration and native initialization allow maximization before display. An early manager show request waits for that display, and a confirmed close during initialization keeps the window closed. If maximization fails, the initialized window still appears with usable controls. Non-WinForms backends read current normal state and geometry together on the GUI thread instead of pairing a new state with old resize-event dimensions. Size sampling and assignment are serialized across event threads, and a sample that completes during closing is discarded. Screen proportions use an available work area rather than a whole-screen estimate; if that area cannot be read, the existing saved proportion is retained. pywebview resize events supply logical pixels, including WinForms. Raw Win32 input and window rectangles remain physical pixels and convert at their native boundaries.

Windows converts the primary work area to 96-DPI logical pixels using the DPI queried on the same thread before caching it. Window proportions therefore use the same units whether DPI awareness is enabled before or after the first probe. An unavailable work-area or DPI query does not replace the saved proportion.

On Windows, the remembered normal position is the top-left corner of the outer window rectangle in physical desktop pixels. It is written when a move or resize loop ends and when the window closes; maximized and minimized states retain the last normal position. Startup restores it only when the draggable part of the custom title bar still overlaps a connected monitor's work area: the visible width must reach at least 96 logical pixels scaled for the window DPI and capped at the draggable width, and the full title bar height must be visible. Otherwise the window keeps its centred placement. Other backends do not restore a saved position.

## Instance GUI preference storage

The current instance's `config/gui.yml` stores native window mode, screen proportions,
the saved Windows window position, launch mode and close preference together with
`mood_board` and `log_layout`.
`mood_board.hiddenLines` and `hiddenGroups` store excluded curves and groups;
`groupOrder`, `defaultOperators` and `views` store ordering and custom views.
Legend clicks, group visibility changes, ordering and saved views submit an
authenticated preference PATCH immediately. Browser local storage remains a fallback;
a failed server save displays the local-preference warning without claiming disk persistence.

The backend and native window process serialize read-modify-write operations through
one instance file lock, read the latest YAML inside that lock and commit atomically.
Malformed existing YAML or a failed write preserves the original file and reports an
error. Before the first preference read or write, missing UI keys are seeded from
the old installation-wide `ui-state.json` in the update cache. Existing GUI keys win.
`ui_state_migrated` marks completion for each instance. The old shared file remains
available to seed other instances; subsequent preference changes stay instance-local.
Configuration imports preserve local GUI preferences as specified by the
[backup contract](config-backup.md#2-import-boundary).

## Failure behavior

When native input installation or a reported system operation fails, the adapter attempts to restore native decorations. The frontend hides its title bar only after restoration succeeds and the bridge reports the disabled capability. A connected bridge still accepts confirmed close commands after the custom title bar is hidden. If restoring decorations also fails, the available native or custom controls stay visible and the shared logger records the failure. Qt versions without system move and resize support use this same recovery path.

A refused or timed-out hit-region update invalidates the frontend's acknowledgement cache. A later layout observation resubmits the measured snapshot even if it matches an earlier successful layout. Failure alone does not start repeated retries.

## Focused verification

From the repository root, run:

```bash
python -m pytest arknights_mower/tests/window_state_tests.py arknights_mower/tests/window_position_tests.py arknights_mower/tests/window_frameless_tests.py arknights_mower/tests/window_regions_tests.py arknights_mower/tests/window_backend_tests.py arknights_mower/tests/window_shell_platform_tests.py arknights_mower/tests/cocoa_window_tests.py arknights_mower/tests/linux_window_tests.py arknights_mower/tests/webview_ui_tests.py arknights_mower/tests/desktop_process_tests.py arknights_mower/tests/webview_response_tests.py
```

From `ui/`, run:

```bash
npm test -- src/window-shell/adapter.test.js src/window-shell/hit-regions.test.js src/components/WindowTitlebar.test.js src/App.test.js
```

Offline tests exercise bridge calls, native substitutes, state, saved proportions, saved position and cleanup. They do not establish real Cocoa, GTK or Qt event delivery. Native acceptance requires dragging, edge and corner resizing, double-click maximization, restoration, mixed display scaling, closing and tray reopening on macOS and Linux X11/Wayland. GTK window-manager cooperation and Qt platform-plugin support remain platform-dependent.
