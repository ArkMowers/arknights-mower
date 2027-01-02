"""Small WinForms adaptation that restores OS-owned frameless window behaviour.

pywebview sets ``FormBorderStyle.None`` for frameless windows, which removes
the native resize frame and the caption styles. This module keeps the caption
visually absent while DWM draws the thin outer border and rounded corners. It
restores the standard sizing and caption styles, and returns native non-client
hit-test codes at the window edges.
Windows still owns the resize loop, the minimize/maximize/snap transitions, DPI
handling, cursor feedback, and multi-monitor interaction.
"""

import ctypes
import sys
from collections.abc import Callable
from ctypes import wintypes
from threading import Lock
from typing import Any

from arknights_mower.utils.log import logger
from arknights_mower.utils.window_shell import (
    DESKTOP_WINDOW_CONTROLS_WIDTH,
    DESKTOP_WINDOW_SIDEBAR_CONTROL_WIDTH,
    DESKTOP_WINDOW_TITLEBAR_HEIGHT,
    WindowSize,
    desktop_window_min_size,
    is_windows,
    window_dpi_scale,
)

_hooks: dict[str, tuple[Any, ...]] = {}

_WS_THICKFRAME = 0x00040000
_WS_MINIMIZEBOX = 0x00020000
_WS_MAXIMIZEBOX = 0x00010000
_WS_SYSMENU = 0x00080000
_WS_CAPTION = 0x00C00000

_WM_NCLBUTTONDOWN = 0x00A1
_HTCLIENT = 1
_HTCAPTION = 2

_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004
_SWP_NOACTIVATE = 0x0010
_SWP_FRAMECHANGED = 0x0020

_MONITOR_DEFAULTTONEAREST = 2
_MONITOR_DEFAULTTONULL = 0

# Minimum visible part of a restored window, in logical pixels, before a saved
# top-left is accepted. Below this the window could not be grabbed reliably.
_MIN_RESTORED_VISIBLE_WIDTH = 96
_MIN_RESTORED_VISIBLE_HEIGHT = 48

_WINDOWS_FRAMELESS_ERROR = "pywebview WinForms window is not available"


def _winforms_window(window: Any):
    """Return the pywebview WinForms BrowserView that backs *window*."""
    from webview.platforms import winforms

    form = winforms.BrowserView.instances.get(window.uid)
    if form is None:
        raise RuntimeError(_WINDOWS_FRAMELESS_ERROR)
    return form


def _winforms_hwnd(window: Any) -> int:
    """Return the native Win32 handle for *window*'s WinForms form."""
    return int(_winforms_window(window).Handle.ToInt64())


def _user32() -> ctypes.WinDLL:
    return ctypes.WinDLL("user32", use_last_error=True)


_RESIZE_EDGE_HIT_TEST = {
    "left": 10,
    "right": 11,
    "top": 12,
    "top-left": 13,
    "top-right": 14,
    "bottom": 15,
    "bottom-left": 16,
    "bottom-right": 17,
}


def frameless_window_style(style: int) -> int:
    """Restore the caption styles the shell needs to animate window motion.

    DWM plays the minimize, maximize/restore and snap transitions only for a
    window that still carries ``WS_CAPTION`` next to the minimize/maximize box
    styles; with the caption bit cleared the window just jumps.

    The caption those styles ask for is not free. This window has a non-client
    area in exactly one place -- the resize frame ``inset_maximized_client`` takes
    back out of a maximized window -- and while the window is maximized that band
    hangs over the screen edge, which is why no caption is ever seen. Move a
    maximized window without restoring it first and the band is dragged into view,
    with a second title bar painted into it directly above the page's own; that is
    the doubled title bar this module now avoids by handing the drag to the
    shell's own move loop, which restores the window instead of moving it.
    """
    return style | (
        _WS_CAPTION | _WS_THICKFRAME | _WS_MINIMIZEBOX | _WS_MAXIMIZEBOX | _WS_SYSMENU
    )


def begin_windows_resize(window: Any, edge: str) -> bool:
    """Start the native sizing loop from an in-window HTML edge grip."""
    hit_test = _RESIZE_EDGE_HIT_TEST.get(edge)
    if hit_test is None:
        return False
    return _begin_windows_drag(window, hit_test)


def begin_windows_move(window: Any) -> bool:
    """Start the native move loop from the in-window HTML title bar.

    Dragging the title bar inside the page can only move the window with
    ``SetWindowPos``, which never reaches the shell's own move handling: edge
    snapping, restoring a maximized window by dragging it away from the screen
    edge, shake, and the snap layout flyout all live in that loop. Handing the
    press back with the caption hit code gives the drag back to the shell.

    The loop owns the mouse until the button comes up, so callers must not wait
    for this call to return.
    """
    return _begin_windows_drag(window, _HTCAPTION)


def _begin_windows_drag(window: Any, hit_code: int) -> bool:
    """Hand a press that landed inside the page back to the shell at *hit_code*."""
    if not is_windows():
        return False

    form = _winforms_window(window)
    hwnd = _winforms_hwnd(window)

    def start_native_drag() -> bool:
        return _hand_press_to_shell(hwnd, hit_code)

    return _run_on_ui_thread(form, start_native_drag)


def _hand_press_to_shell(hwnd: int, hit_code: int) -> bool:
    """Replay the press at the cursor as the non-client message the shell tracks.

    ``ReleaseCapture`` first, because the page already holds the capture from its
    own mouse-down; without it the shell's loop never sees the movement.

    The message only starts the loop for the active window; the shell activates
    the window from the same press that armed the page, so by the time the page
    hands the press over ``WM_ACTIVATE`` has already been through.
    """
    user32 = _user32()
    user32.ReleaseCapture.argtypes = []
    user32.ReleaseCapture.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.SendMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.SendMessageW.restype = ctypes.c_ssize_t
    point = _POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        raise ctypes.WinError(ctypes.get_last_error())
    user32.ReleaseCapture()
    position = ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF)
    user32.SendMessageW(hwnd, _WM_NCLBUTTONDOWN, hit_code, position)
    return True


def _run_on_ui_thread(form: Any, action: Any) -> bool:
    """Run *action* on the WinForms UI thread; that thread owns the window."""
    if form.InvokeRequired:
        from System import Boolean, Func

        return bool(form.Invoke(Func[Boolean](action)))
    return action()


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class _MINMAXINFO(ctypes.Structure):
    _fields_ = [
        ("ptReserved", _POINT),
        ("ptMaxSize", _POINT),
        ("ptMaxPosition", _POINT),
        ("ptMinTrackSize", _POINT),
        ("ptMaxTrackSize", _POINT),
    ]


class _NCCALCSIZE_PARAMS(ctypes.Structure):
    _fields_ = [
        ("rgrc", _RECT * 3),
        ("lppos", ctypes.c_void_p),
    ]


class _MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", _RECT),
        ("rcWork", _RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def install_windows_frameless_resize(
    window: Any,
    initial_size: WindowSize,
    min_size: WindowSize,
    *,
    on_ready: Callable[[], None] | None = None,
) -> bool:
    """Attempt frame calibration and loaded layout refresh before signaling ready."""
    if not is_windows():
        return False
    setup_lock = Lock()
    frame_setup_finished = False
    page_loaded = False
    layout_started = False

    def install_after_show() -> None:
        nonlocal frame_setup_finished
        try:
            _install_hook(window, initial_size, min_size)
        except Exception:
            logger.exception("Failed to install Windows frameless resize support")
        finally:
            with setup_lock:
                frame_setup_finished = True
        finish_setup()

    def finish_setup() -> None:
        nonlocal layout_started
        # pywebview runs shown and loaded handlers on different threads. The
        # layout refresh must consume the calibrated frame before signaling ready.
        with setup_lock:
            if not frame_setup_finished or not page_loaded or layout_started:
                return
            layout_started = True
        try:
            _refresh_webview_layout(window)
        except Exception:
            logger.exception(
                "Failed to refresh the WebView layout after startup sizing"
            )
        if on_ready is not None:
            on_ready()

    def refresh_after_load() -> None:
        nonlocal page_loaded
        with setup_lock:
            page_loaded = True
        finish_setup()

    window.events.shown += install_after_show
    window.events.loaded += refresh_after_load
    return True


def _refresh_webview_layout(window: Any) -> None:
    """Make WebView2 consume the DPI-corrected outer size after navigation.

    The WebView2 controller can exist before Mower calibrates the frameless form
    to its requested logical size. On a scaled display the control
    can retain its smaller pre-calibration surface until the next user resize.
    A one-physical-pixel native resize, immediately restored, lets WinForms
    perform its normal DockStyle.Fill layout after WebView2 is ready.
    """
    hwnd = _winforms_hwnd(window)
    user32 = _user32()
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    rect = _RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise ctypes.WinError(ctypes.get_last_error())

    width = rect.right - rect.left
    height = rect.bottom - rect.top
    swp_flags = _SWP_NOMOVE | _SWP_NOZORDER | _SWP_NOACTIVATE
    if not user32.SetWindowPos(hwnd, None, 0, 0, width + 1, height, swp_flags):
        raise ctypes.WinError(ctypes.get_last_error())
    if not user32.SetWindowPos(hwnd, None, 0, 0, width, height, swp_flags):
        raise ctypes.WinError(ctypes.get_last_error())


def _install_hook(
    window: Any,
    initial_size: WindowSize,
    min_size: WindowSize,
) -> None:
    hwnd = _winforms_hwnd(window)
    user32 = _user32()
    long_ptr = ctypes.c_ssize_t
    wnd_proc_type = ctypes.WINFUNCTYPE(
        long_ptr,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )

    get_window_long = user32.GetWindowLongPtrW
    get_window_long.argtypes = [wintypes.HWND, ctypes.c_int]
    get_window_long.restype = long_ptr

    set_window_long = user32.SetWindowLongPtrW
    set_window_long.argtypes = [wintypes.HWND, ctypes.c_int, long_ptr]
    set_window_long.restype = long_ptr

    call_window_proc = user32.CallWindowProcW
    call_window_proc.argtypes = [
        long_ptr,
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    call_window_proc.restype = long_ptr

    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.IsZoomed.argtypes = [wintypes.HWND]
    user32.IsZoomed.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.MonitorFromRect.argtypes = [ctypes.POINTER(_RECT), wintypes.DWORD]
    user32.MonitorFromRect.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL
    get_dpi_for_window = getattr(user32, "GetDpiForWindow", None)
    if get_dpi_for_window is not None:
        get_dpi_for_window.argtypes = [wintypes.HWND]
        get_dpi_for_window.restype = wintypes.UINT

    gwlp_wndproc = -4
    gwl_style = -16
    wm_nccalcsize = 0x0083
    wm_nchittest = 0x0084
    wm_getminmaxinfo = 0x0024
    wm_ncdestroy = 0x0082
    wm_size = 0x0005
    wm_windowposchanged = 0x0047
    wm_cancelmode = 0x001F
    wm_entersizemove = 0x0231
    wm_exitsizemove = 0x0232
    wm_restore_normal_rect = 0x8001  # WM_APP + 1

    size_restored = 0
    size_maximized = 2

    htclient = _HTCLIENT
    htcaption = _HTCAPTION

    sm_cxsizeframe = 32
    sm_cysizeframe = 33
    sm_cxpaddedborder = 92

    def window_scale() -> float:
        return window_dpi_scale(hwnd)

    def system_metric(metric: int) -> int:
        metric_for_dpi = getattr(user32, "GetSystemMetricsForDpi", None)
        if get_dpi_for_window is not None and metric_for_dpi is not None:
            metric_for_dpi.argtypes = [ctypes.c_int, wintypes.UINT]
            metric_for_dpi.restype = ctypes.c_int
            return int(metric_for_dpi(metric, get_dpi_for_window(hwnd)))
        return int(user32.GetSystemMetrics(metric))

    def frame_thickness() -> tuple[int, int]:
        """Width and height of the resize frame the shell draws, per DPI."""
        return (
            system_metric(sm_cxsizeframe) + system_metric(sm_cxpaddedborder),
            system_metric(sm_cysizeframe) + system_metric(sm_cxpaddedborder),
        )

    def restored_position(
        width: int, height: int, scale: float
    ) -> tuple[int, int] | None:
        """Top-left remembered from the last session, or None when unusable.

        The stored point is in physical desktop pixels and may be negative on
        multi-monitor layouts. It is accepted only when the draggable part of
        the custom title bar still overlaps a connected monitor's work area,
        so a removed display, a taskbar or a changed desktop falls back to the
        centred default instead of opening the window out of reach.
        """
        try:
            from arknights_mower.utils.config.gui import load_window_position

            saved = load_window_position()
        except Exception:
            logger.exception("Failed to load the saved window position")
            return None
        if saved is None:
            return None
        left, top = saved
        # Check the draggable title bar, not the whole frame: only that strip
        # lets the user grab the window again. The work area excludes the
        # taskbar, and the full title bar height must stay visible so the
        # strip cannot sit above the screen while the frame below still shows.
        titlebar = _RECT(
            left + round(DESKTOP_WINDOW_SIDEBAR_CONTROL_WIDTH * scale),
            top,
            left + width - round(DESKTOP_WINDOW_CONTROLS_WIDTH * scale),
            top + round(DESKTOP_WINDOW_TITLEBAR_HEIGHT * scale),
        )
        monitor = user32.MonitorFromRect(ctypes.byref(titlebar), _MONITOR_DEFAULTTONULL)
        if not monitor:
            return None
        info = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return None
        visible_width = min(titlebar.right, info.rcWork.right) - max(
            titlebar.left, info.rcWork.left
        )
        visible_height = min(titlebar.bottom, info.rcWork.bottom) - max(
            titlebar.top, info.rcWork.top
        )
        required_width = min(
            titlebar.right - titlebar.left,
            round(_MIN_RESTORED_VISIBLE_WIDTH * scale),
        )
        required_height = min(
            titlebar.bottom - titlebar.top,
            round(_MIN_RESTORED_VISIBLE_HEIGHT * scale),
        )
        if visible_width < required_width or visible_height < required_height:
            return None
        return left, top

    def hit_test(l_param: int) -> int:
        rect = _RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return htclient

        x = ctypes.c_short(l_param & 0xFFFF).value
        y = ctypes.c_short((l_param >> 16) & 0xFFFF).value
        frame_x, frame_y = frame_thickness()

        maximized = bool(user32.IsZoomed(hwnd))
        left = not maximized and rect.left <= x < rect.left + frame_x
        right = not maximized and rect.right - frame_x <= x < rect.right
        top = not maximized and rect.top <= y < rect.top + frame_y
        bottom = not maximized and rect.bottom - frame_y <= y < rect.bottom

        if top and left:
            return _RESIZE_EDGE_HIT_TEST["top-left"]
        if top and right:
            return _RESIZE_EDGE_HIT_TEST["top-right"]
        if bottom and left:
            return _RESIZE_EDGE_HIT_TEST["bottom-left"]
        if bottom and right:
            return _RESIZE_EDGE_HIT_TEST["bottom-right"]
        if left:
            return _RESIZE_EDGE_HIT_TEST["left"]
        if right:
            return _RESIZE_EDGE_HIT_TEST["right"]
        if top:
            return _RESIZE_EDGE_HIT_TEST["top"]
        if bottom:
            return _RESIZE_EDGE_HIT_TEST["bottom"]
        scale = window_scale()
        in_titlebar = y < rect.top + round(DESKTOP_WINDOW_TITLEBAR_HEIGHT * scale)
        after_sidebar_control = x >= rect.left + round(
            DESKTOP_WINDOW_SIDEBAR_CONTROL_WIDTH * scale
        )
        before_controls = x < rect.right - round(DESKTOP_WINDOW_CONTROLS_WIDTH * scale)
        if in_titlebar and after_sidebar_control and before_controls:
            return htcaption
        return htclient

    def inset_maximized_client(l_param: int) -> None:
        """Keep the maximized client area on the work area.

        The shell grows a maximized caption window by one resize frame on every
        side, so that the frame itself hangs over the screen edges and the
        taskbar and the client area lands on the work area. Here the client
        normally covers the whole window, so that growth would push the WebView
        over the taskbar instead; pull the client back in by the same frame.
        """
        if not user32.IsZoomed(hwnd):
            return
        params = ctypes.cast(l_param, ctypes.POINTER(_NCCALCSIZE_PARAMS)).contents
        frame_x, frame_y = frame_thickness()
        rect = params.rgrc[0]
        rect.left += frame_x
        rect.top += frame_y
        rect.right -= frame_x
        rect.bottom -= frame_y

    def constrain_maximized_bounds(l_param: int) -> None:
        minmax = ctypes.cast(l_param, ctypes.POINTER(_MINMAXINFO)).contents
        scale = window_scale()
        current_min = desktop_window_min_size()
        minmax.ptMinTrackSize.x = round(current_min.width * scale)
        minmax.ptMinTrackSize.y = round(current_min.height * scale)

        monitor = user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
        if not monitor:
            return
        info = _MONITORINFO(cbSize=ctypes.sizeof(_MONITORINFO))
        if not user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return

        minmax.ptMaxPosition.x = info.rcWork.left - info.rcMonitor.left
        minmax.ptMaxPosition.y = info.rcWork.top - info.rcMonitor.top
        minmax.ptMaxSize.x = info.rcWork.right - info.rcWork.left
        minmax.ptMaxSize.y = info.rcWork.bottom - info.rcWork.top

    original_proc = get_window_long(hwnd, gwlp_wndproc)
    normal_rect: _RECT | None = None
    # A window created already maximized (saved launch state) never sent
    # WM_SIZE for that zoom, so seed the flag from the live window state;
    # otherwise its first restore would skip the remembered normal rect.
    was_maximized = bool(user32.IsZoomed(hwnd))
    restore_pending = False
    shell_owns_modal_loop = False
    last_saved_position: tuple[int, int] | None = None

    def remember_window_position() -> None:
        """Persist the restored top-left after a move and when closing.

        ``normal_rect`` is only updated while the window is neither maximized
        nor minimized, so saving it keeps the last restored position even when
        the app is closed maximized. Writes happen on the WinForms UI thread;
        unchanged positions are skipped to avoid rewriting gui.yml on every
        resize.
        """
        nonlocal last_saved_position
        if normal_rect is None:
            return
        position = (int(normal_rect.left), int(normal_rect.top))
        if position == last_saved_position:
            return
        try:
            from arknights_mower.utils.config.gui import save_window_position

            save_window_position(*position)
        except Exception:
            logger.exception("Failed to save the window position")
            return
        last_saved_position = position

    @wnd_proc_type
    def window_proc(
        message_hwnd: int,
        message: int,
        w_param: int,
        l_param: int,
    ) -> int:
        nonlocal normal_rect, restore_pending, was_maximized, shell_owns_modal_loop
        try:
            if message == wm_restore_normal_rect:
                if normal_rect is not None:
                    width = normal_rect.right - normal_rect.left
                    height = normal_rect.bottom - normal_rect.top
                    user32.SetWindowPos(
                        hwnd,
                        None,
                        normal_rect.left,
                        normal_rect.top,
                        width,
                        height,
                        _SWP_NOZORDER | _SWP_NOACTIVATE,
                    )
                restore_pending = False
                return 0
            # Keep the WebView client flush with the real outer window, except
            # when maximized, where the shell's frame growth has to be taken
            # back out. DWM still owns clipping, shadow and the outer corner.
            if message == wm_nccalcsize:
                if w_param:  # TRUE: lParam is NCCALCSIZE_PARAMS, not a plain RECT
                    inset_maximized_client(l_param)
                return 0
            if message == wm_nchittest:
                result = hit_test(l_param)
                if result != htclient:
                    return result
            if message == wm_getminmaxinfo:
                call_window_proc(original_proc, message_hwnd, message, w_param, l_param)
                constrain_maximized_bounds(l_param)
                return 0
            if message == wm_size:
                result = call_window_proc(
                    original_proc, message_hwnd, message, w_param, l_param
                )
                if w_param == size_maximized:
                    was_maximized = True
                elif w_param == size_restored and was_maximized:
                    was_maximized = False
                    # Dragging a maximized window away from the screen edge
                    # restores it from inside the shell's move loop, and the
                    # restore arrives after WM_ENTERSIZEMOVE (the order the loop
                    # itself uses, read off the message journal). Forcing the
                    # remembered rect would fight the drag, so while the shell
                    # owns the loop let it keep the geometry it picked and let
                    # that position become the remembered one.
                    if not shell_owns_modal_loop:
                        restore_pending = True
                        user32.PostMessageW(hwnd, wm_restore_normal_rect, 0, 0)
                return result
            if message == wm_entersizemove:
                shell_owns_modal_loop = True
            elif message in (wm_exitsizemove, wm_cancelmode):
                # WM_CANCELMODE is the loop's own way out when it is cancelled
                # instead of finished, so the latch cannot outlive its loop.
                shell_owns_modal_loop = False
                if message == wm_exitsizemove:
                    # normal_rect already holds the rect chosen by this loop
                    # (including a maximized window restored by dragging).
                    remember_window_position()
            if message == wm_windowposchanged:
                if user32.IsIconic(hwnd):
                    # WinForms updates client bounds after the nested WM_SIZE.
                    # Keep DockStyle.Fill from shrinking WebView2 to the iconic
                    # rectangle, which can remain visible during restore until
                    # the throttled renderer paints the page at its restored size.
                    form = _winforms_window(window)
                    form.SuspendLayout()
                    try:
                        return call_window_proc(
                            original_proc, message_hwnd, message, w_param, l_param
                        )
                    finally:
                        try:
                            form.ResumeLayout(False)
                        except Exception:
                            logger.exception("Failed to resume minimized window layout")
                result = call_window_proc(
                    original_proc, message_hwnd, message, w_param, l_param
                )
                if (
                    not user32.IsZoomed(hwnd)
                    and not user32.IsIconic(hwnd)
                    and not was_maximized
                    and not restore_pending
                ):
                    rect = _RECT()
                    if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                        normal_rect = rect
                return result
            if message == wm_ncdestroy:
                remember_window_position()
                result = call_window_proc(
                    original_proc, message_hwnd, message, w_param, l_param
                )
                _hooks.pop(window.uid, None)
                return result
        except Exception:
            logger.exception("Windows frameless message handling failed")
        return call_window_proc(original_proc, message_hwnd, message, w_param, l_param)

    ctypes.set_last_error(0)
    previous_proc = set_window_long(
        hwnd,
        gwlp_wndproc,
        ctypes.cast(window_proc, ctypes.c_void_p).value,
    )
    if not previous_proc and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    # Keep the delegate alive as soon as Win32 owns its function pointer. If a
    # later sizing call fails, garbage-collecting it would leave a dangling
    # WNDPROC on a still-live window.
    _hooks[window.uid] = (window_proc, original_proc)

    original_rect = _RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(original_rect)):
        raise ctypes.WinError(ctypes.get_last_error())

    style = get_window_long(hwnd, gwl_style)
    ctypes.set_last_error(0)
    previous_style = set_window_long(
        hwnd,
        gwl_style,
        frameless_window_style(style),
    )
    if not previous_style and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())

    scale = window_scale()
    target_width = round(initial_size.width * scale)
    target_height = round(initial_size.height * scale)
    target_left = (
        original_rect.left
        + (original_rect.right - original_rect.left - target_width) // 2
    )
    target_top = (
        original_rect.top
        + (original_rect.bottom - original_rect.top - target_height) // 2
    )
    saved_position = restored_position(target_width, target_height, scale)
    if saved_position is not None:
        target_left, target_top = saved_position
        last_saved_position = saved_position
    swp_flags = _SWP_NOZORDER | _SWP_NOACTIVATE | _SWP_FRAMECHANGED
    if not user32.SetWindowPos(
        hwnd,
        None,
        target_left,
        target_top,
        target_width,
        target_height,
        swp_flags,
    ):
        raise ctypes.WinError(ctypes.get_last_error())

    # Seed the restored rect used by the maximize/restore handling above.
    # A window created maximized reports its zoomed rect, which must not
    # become the remembered normal position.
    if not user32.IsZoomed(hwnd) and not user32.IsIconic(hwnd):
        applied = _RECT()
        if user32.GetWindowRect(hwnd, ctypes.byref(applied)):
            normal_rect = applied
    if normal_rect is None:
        normal_rect = _RECT(
            target_left,
            target_top,
            target_left + target_width,
            target_top + target_height,
        )

    # SWP_FRAMECHANGED rebuilds the non-client frame. Apply the final DWM
    # policy afterwards so DWM owns the outer corner and thin window border.
    _apply_dwm_window_chrome(hwnd)


def _apply_dwm_window_chrome(hwnd: int) -> None:
    """Let DWM draw the native rounded corner and system window border."""
    if sys.getwindowsversion().build < 22000:
        return
    try:
        dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        set_attribute = dwmapi.DwmSetWindowAttribute
        set_attribute.argtypes = [
            wintypes.HWND,
            wintypes.DWORD,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        set_attribute.restype = ctypes.c_long
        attributes = (
            (33, wintypes.DWORD(2)),  # DWMWA_WINDOW_CORNER_PREFERENCE: ROUND
            (34, wintypes.DWORD(0xFFFFFFFF)),  # DWMWA_BORDER_COLOR: COLOR_DEFAULT
        )
        for attribute, value in attributes:
            result = set_attribute(
                hwnd,
                attribute,
                ctypes.byref(value),
                ctypes.sizeof(value),
            )
            if result:
                logger.debug(
                    "DWM window chrome attribute %s is not supported (HRESULT %#x)",
                    attribute,
                    result & 0xFFFFFFFF,
                )
    except (AttributeError, OSError):
        # These attributes are available on Windows 11. Older supported
        # systems keep their normal compositor-owned rendering.
        logger.debug("DWM window chrome policy is not supported", exc_info=True)
