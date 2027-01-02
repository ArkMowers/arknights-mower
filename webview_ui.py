#!/usr/bin/env python3
import multiprocessing as mp
import os
import platform
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote

if __name__ == "__main__" and sys.argv[1:] == ["--check-recognition-models"]:
    # Exercise both NumPy pickle formats before opening a window or a device.
    try:
        from arknights_mower.models import navigation
        from arknights_mower.utils.matcher import SVC_MODEL
        from arknights_mower.utils.vision_np import linear_svc_predict

        linear_svc_predict((1.0,) * 4, SVC_MODEL["w"], SVC_MODEL["b"])
        if not navigation:
            sys.exit("Empty navigation model")
    except Exception as exc:
        # An uncaught exception opens a blocking dialog in windowed builds.
        sys.exit(f"Recognition model check failed: {exc}")
    sys.exit(0)

if __name__ == "__main__" and sys.argv[1:2] == ["--repair-permissions"]:
    from arknights_mower.utils.windows_permissions import main as repair_permissions

    sys.exit(repair_permissions(sys.argv[2:]))

if __name__ == "__main__" and sys.argv[1:2] == ["--shared-ocr-service"]:
    from arknights_mower.utils.ocr_service import main as shared_ocr_main

    shared_ocr_main()
    sys.exit()

if __name__ == "__main__" and sys.argv[1:2] == ["--maa-bridge"]:
    from arknights_mower.utils.maa_bridge_client import main as maa_bridge_main

    sys.exit(maa_bridge_main(sys.argv[2:]))

if __name__ == "__main__" and sys.argv[1:2] == ["--maa-runtime-worker"]:
    from arknights_mower.utils.maa_process import worker_main

    worker_main()
    sys.exit()

if __name__ == "__main__" and sys.argv[1:2] == ["--jpeg-encode-worker"]:
    from arknights_mower.utils.jpeg_worker import worker_main

    worker_main(*sys.argv[2:])
    sys.exit()

# Worker flags precede supervision; spawned helpers never open another instance.
_supervised_instance = sys.argv[1:2] == ["--supervised-instance"]
if __name__ == "__main__" and _supervised_instance:
    del sys.argv[1]

if __name__ == "__main__" and sys.argv[1:2] == ["--process-control-worker"]:
    from arknights_mower.utils.process_control import worker_main

    worker_main(sys.argv[2])
    sys.exit()

# The copied frozen updater must run before importing Flask, config or any GUI.
if __name__ == "__main__" and sys.argv[1:2] == ["--software-update-worker"]:
    from arknights_mower.utils.software_update_worker import main as update_main

    update_main(sys.argv[2])
    sys.exit()

# The frozen launcher has no standalone Python, so a MAA connectivity check that
# asked for "-c <script>" would spawn a second desktop window. Route it here
# instead; the process runs the check and exits before opening any window.
if __name__ == "__main__" and sys.argv[1:2] == ["--maa-check-worker"]:
    from arknights_mower.utils.maa_check import worker_main

    worker_main(sys.argv[2])
    sys.exit()

if __name__ == "__main__" and sys.argv[1:] == ["--preview"]:
    from arknights_mower.utils.desktop_preview import run_preview

    sys.exit(run_preview())

# Linux 版独立包运行期需要宿主提供 GTK/WebKit2 原生库与 typelib，PyInstaller 只把
# pywebview 的 Python 依赖打进包。这份提示在窗口后端初始化失败时展示，直接给出
# 三个发行版的安装命令，避免用户对着裸 ImportError 无从下手。
_LINUX_WEBVIEW_INSTALL_HINT = (
    "Linux 版 mower 需要宿主安装 GTK/WebKit2 原生库，窗口后端无法初始化。\n\n"
    "Debian / Ubuntu：\n"
    "    sudo apt install libgtk-3-0 libwebkit2gtk-4.1-0 gir1.2-webkit2-4.1 gir1.2-gtk-3.0 gir1.2-soup-3.0\n"
    "Fedora：\n"
    "    sudo dnf install webkit2gtk4.1 gi-girepository libgtk-3\n"
    "Arch Linux：\n"
    "    sudo pacman -S webkit2gtk-4.1 gobject-introspection\n\n"
    "安装完成后重新运行 mower。更完整的说明见 docs/cookbook/packaging.md 的 Linux 一节。"
)


def _linux_webview_backend_available() -> bool:
    # 按 pywebview guilib.initialize 的调度：PYWEBVIEW_GUI 优先，其次
    # KDE_FULL_SESSION 触发 Qt，否则默认 GTK 优先。
    requested_gui = os.environ.get("PYWEBVIEW_GUI", "").strip().lower()
    if requested_gui not in ("qt", "gtk"):
        requested_gui = "qt" if "KDE_FULL_SESSION" in os.environ else None
    candidates = (
        ["webview.platforms.qt", "webview.platforms.gtk"]
        if requested_gui == "qt"
        else ["webview.platforms.gtk", "webview.platforms.qt"]
    )
    for module in candidates:
        # GTK 后端还会因宿主缺 typelib 抛 ValueError，Qt 后端只抛 ImportError，
        # 与 guilib 的 import_gtk / import_qt 保持一致。
        errors = (
            (ImportError, ValueError) if module.endswith(".gtk") else (ImportError,)
        )
        try:
            __import__(module)
            return True
        except errors:
            continue
    return False


if __name__ == "__main__" and sys.argv[1:] == ["--check-linux-webview-backend"]:
    sys.exit(0 if _linux_webview_backend_available() else 2)


def linux_webview_backend_error() -> str | None:
    """在独立进程检查窗口后端，避免托盘和窗口继承已初始化的 GTK。"""
    if platform.system() not in ("Linux", "OpenBSD"):
        return None
    if getattr(sys, "frozen", False):
        command = [Path(sys.executable).with_name("mower")]
    else:
        command = [sys.executable, Path(__file__).resolve()]
    try:
        result = subprocess.run([*command, "--check-linux-webview-backend"], timeout=15)
    except subprocess.TimeoutExpired:
        return "窗口后端检查超时。"
    except OSError as exc:
        return f"无法启动窗口后端检查进程：{exc}"
    if result.returncode == 2:
        return _LINUX_WEBVIEW_INSTALL_HINT
    if result.returncode:
        return f"窗口后端检查进程异常退出，退出码 {result.returncode}。"
    return None


def exit_if_webview_backend_missing():
    """Linux 上窗口后端缺失时输出安装指引并退出；其它平台直接返回。"""
    backend_error = linux_webview_backend_error()
    if backend_error is None:
        return
    print(backend_error, file=sys.stderr)
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("arknights-mower", backend_error)
        root.destroy()
    except Exception:
        pass  # 无显示环境（如 headless）时 stderr 已足够
    sys.exit(1)


# 托盘开关窗口是杀进程重建（见 webview_window / start_tray），新窗口尺寸读
# gui.yml。Windows WebView2 在窗口初始化/销毁路径会触发极小/零尺寸 resized，
# 若当成立即写回配置，下次打开就缩成一团——下限钳制挡住这些残留事件。
MIN_WINDOW_SIZE = 100
# 仅在 gui.yml 缺失或内容损坏（极小/零/非数字）时兜底，避免坏尺寸被读进创建
# 并再次持久化。窗口尺寸落在实例 gui.yml，与界面偏好共用锁后更新。
DEFAULT_WINDOW_SIZE = (1450, 850)


def sanitize_window_size(width, height, min_size=MIN_WINDOW_SIZE):
    """返回合法的窗口尺寸；极小/零/非数字视为销毁路径的残留事件，返回 None。"""
    try:
        w = int(width)
        h = int(height)
    except (TypeError, ValueError, OverflowError):
        return None
    if w < min_size or h < min_size:
        return None
    return (w, h)


def resolve_window_size(width, height, min_size=MIN_WINDOW_SIZE):
    """校验并返回合法的初始尺寸；损坏（极小/零/非数字）时兜底到默认启动尺寸。"""
    return sanitize_window_size(width, height, min_size) or DEFAULT_WINDOW_SIZE


def splash_screen(queue):
    import tkinter as tk
    from tkinter.font import Font

    from PIL import Image, ImageTk

    from arknights_mower.utils.path import get_path

    root = tk.Tk()
    container = tk.Frame(root)

    logo_path = get_path("@internal/logo.png")
    img = Image.open(logo_path)
    img = ImageTk.PhotoImage(img)
    canvas = tk.Canvas(container, width=256, height=256)
    canvas.create_image(128, 128, image=img)
    canvas.pack()

    title_font = Font(size=24)
    title_label = tk.Label(
        container,
        text="arknights-mower",
        font=title_font,
    )
    title_label.pack()

    loading_label = tk.Label(container)
    loading_label.pack()

    container.pack(expand=1)
    root.overrideredirect(True)

    window_width = 500
    window_height = 400
    screen_width = root.winfo_screenwidth()
    screen_height = root.winfo_screenheight()
    x = int(screen_width / 2 - window_width / 2)
    y = int(screen_height / 2 - window_height / 2)
    root.geometry(f"{window_width}x{window_height}+{x}+{y}")

    def recv_msg():
        try:
            msg = queue.get(False)
            if msg["type"] == "text":
                loading_label.config(text=msg["data"] + "……")
                root.after(100, recv_msg)
            elif msg["type"] == "dialog":
                from tkinter import messagebox

                root.withdraw()
                messagebox.showerror("arknights-mower", msg["data"])
                root.destroy()
        except Exception:
            pass

    root.after(100, recv_msg)
    root.mainloop()


def build_window_title(instance_name, port):
    if instance_name:
        return f"mower@{port}({instance_name})"
    return f"mower@{port}"


def title_version(resource_version=None):
    """窗口标题里的版本串：软件版本后追加资源包版本号（尽力读取，失败只显示软件版本）。"""
    from arknights_mower.__init__ import __version__

    if resource_version is None:
        try:
            from arknights_mower.utils.resource_version import check_resource_update

            resource_version = (
                check_resource_update(local_only=True).get("current_display") or ""
            )
        except Exception:
            resource_version = ""
    if resource_version:
        return f"{__version__} - {resource_version}"
    return __version__


def window_title(instance_name, port, resource_version=None):
    """完整窗口标题：应用版本 + 资源包版本（若有）+ 实例标识。"""
    return f"arknights-mower {title_version(resource_version)} - {build_window_title(instance_name, port)}"


def append_query_param(url, key, value):
    if not value:
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}{key}={quote(value)}"


def start_tray(queue, instance_name, port, url):
    from PIL import Image
    from pystray import Icon, Menu, MenuItem

    from arknights_mower.utils.path import get_path
    from arknights_mower.utils.update_runtime import hide_macos_dock_icon

    hide_macos_dock_icon()

    logo_path = get_path("@internal/logo.png")
    img = Image.open(logo_path)

    title = build_window_title(instance_name, port)

    def open_browser():
        import webbrowser

        webbrowser.open(url)

    icon = Icon(
        name="arknights-mower",
        icon=img,
        menu=Menu(
            MenuItem(
                text=title,
                action=None,
                enabled=False,
            ),
            Menu.SEPARATOR,
            MenuItem(
                text="打开/关闭窗口",
                action=lambda: queue.put("toggle"),
                default=True,
            ),
            MenuItem(
                text="在浏览器中打开网页面板",
                action=open_browser,
            ),
            Menu.SEPARATOR,
            MenuItem(
                text="关闭实例",
                action=lambda: queue.put("exit"),
            ),
        ),
        title=title,
    )
    icon.run()


def webview_window(
    child_conn,
    global_space,
    instance_name,
    host,
    port,
    url,
    tray,
    log_queue=None,
    wait_for_startup=False,
):
    import sys
    from threading import Lock, Thread

    import webview

    webview.settings["ALLOW_DOWNLOADS"] = True

    from arknights_mower.utils import path

    path.global_space = global_space

    if log_queue is not None:
        from arknights_mower.utils import log as mower_log

        mower_log.bind_mp_queue(log_queue)

    from arknights_mower.utils import config
    from arknights_mower.utils.config.gui import (
        load_window_launch_mode,
        load_window_mode,
        load_window_ratio,
        save_window_mode,
        save_window_ratio,
    )
    from arknights_mower.utils.window_backend import (
        SUPPORTED_BACKENDS,
        prepare_window_backend,
    )
    from arknights_mower.utils.window_shell import (
        WindowSize,
        attach_window_shell,
        default_desktop_window_size,
        desktop_window_min_size,
        ratio_from_window_size,
        window_background_color,
        window_size_from_ratio,
    )

    global width
    global height

    def can_open():
        if not wait_for_startup:
            return True
        # The supervisor owns the startup deadline. A separate timeout here can
        # discard an open command while the child still owns its pipe.
        try:
            return child_conn.recv() == "open"
        except (EOFError, OSError):
            return False

    config.load_conf()
    try:
        backend = prepare_window_backend()
    except Exception:
        from arknights_mower.utils.log import logger

        logger.exception("WebView 窗口后端初始化失败，回退为浏览器打开")
        import webbrowser

        if can_open():
            webbrowser.open(url)
        return
    windows_native = backend == "winforms"
    shell_enabled = backend in SUPPORTED_BACKENDS
    managed = os.environ.get("MOWER_MANAGED") == "1"
    theme = config.conf.theme
    ratio = load_window_ratio()
    if ratio:
        width, height = window_size_from_ratio(ratio)
    else:
        width, height = default_desktop_window_size()
    launch_mode = load_window_launch_mode() if shell_enabled else "normal"
    startup_mode = load_window_mode() if launch_mode == "last" else launch_mode
    # WinForms calibrates its normal frame after shown. Cocoa uses our native
    # adapter to maximize without fullscreen. Keep both invisible until ready;
    # GTK and Qt support a maximized first map directly.
    startup_hidden = startup_mode == "maximized" and backend in ("winforms", "cocoa")
    # Guard the initial window setup and teardown; pywebview can emit transient
    # resize/restore events in both phases.
    mode_ready = False
    closing = False
    # WinForms preserves its native initialization barrier. Other backends
    # validate every size against current native state, so a coalesced state
    # notification cannot leave their normal-size persistence blocked.
    startup_maximize_pending = windows_native and startup_mode == "maximized"
    normal_size_lock = Lock()
    startup_mode_lock = Lock()
    windows_layout_ready = not windows_native

    window_url = append_query_param(url, "window_shell", "1") if shell_enabled else url
    window_url = append_query_param(window_url, "window_theme", theme)
    window_url = append_query_param(window_url, "mower_version", title_version())

    def window_size(w, h):
        global width
        global height
        if closing or (shell_enabled and (not mode_ready or startup_maximize_pending)):
            return
        if shell_enabled and not windows_native:
            if not bridge.wait_until_ready():
                return
            # Event arguments can belong to an older maximize/restore cycle.
            # Read the current geometry and normal state together on the GUI
            # thread, then serialize writes across pywebview event threads.
            with normal_size_lock:
                sample = bridge.get_normal_size()
                if closing or sample is None:
                    return
                logical = sanitize_window_size(*sample)
                if logical is not None:
                    width, height = logical
            return
        if windows_native:
            try:
                import ctypes
                from ctypes import wintypes

                from arknights_mower.utils.windows_frameless import _winforms_hwnd

                hwnd = _winforms_hwnd(window)
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.IsZoomed.argtypes = [wintypes.HWND]
                user32.IsIconic.argtypes = [wintypes.HWND]
                if user32.IsZoomed(hwnd) or user32.IsIconic(hwnd):
                    return  # Never persist maximized dimensions as normal size.
            except Exception:
                return  # An unavailable native state is not a valid size sample.
        # pywebview 6.2.1 的 resize 事件已使用逻辑像素，包括 WinForms。
        logical = sanitize_window_size(w, h)
        if logical is not None:
            width, height = logical

    min_size = desktop_window_min_size()
    window = webview.create_window(
        window_title(instance_name, port),
        window_url,
        text_select=True,
        confirm_close=not (tray or managed),
        width=width,
        height=height,
        min_size=min_size,
        resizable=True,
        hidden=startup_hidden,
        maximized=startup_mode == "maximized" and not startup_hidden,
        frameless=shell_enabled,
        # Preserve page link drag/drop. easy_drag=False separately disables
        # whole-page window dragging.
        draggable=True,
        easy_drag=False,
        shadow=True,
        background_color=window_background_color(theme),
    )
    from arknights_mower.utils.webview_response import configure_response_observation

    if backend in ("winforms", "cocoa"):
        from arknights_mower.utils.plan_file_dialog import expose_plan_file_dialog

        expose_plan_file_dialog(window, backend, url)
    configure_response_observation(window)
    window.events.resized += window_size
    bridge = attach_window_shell(
        window,
        initial_size=WindowSize(width, height),
        tray_enabled=tray and not managed,
        backend=backend,
        managed=managed,
    )

    def on_closing():
        nonlocal closing
        if bridge.request_native_close():
            return False
        closing = True

    def remember_mode(mode: str):
        nonlocal startup_maximize_pending
        if mode == "maximized":
            startup_maximize_pending = False
        if mode_ready and not closing:
            save_window_mode(mode)

    # The window close event is not an exit request: it only stops size
    # persistence. With the tray enabled, closing the window leaves this
    # instance running in the tray, and the application exits through the
    # supervisor loop instead of this event.
    window.events.closing += on_closing
    if windows_native:
        window.events.maximized += lambda: remember_mode("maximized")
        window.events.restored += lambda: remember_mode("normal")
    else:
        bridge.on_mode_changed = remember_mode

    def restore_startup_mode():
        nonlocal mode_ready, startup_maximize_pending, startup_hidden
        if mode_ready or closing or not windows_layout_ready:
            return
        if not bridge.wait_until_ready():
            return
        with startup_mode_lock:
            if mode_ready or closing:
                return
            mode_ready = True
        if startup_hidden:
            if not bridge.maximize():
                startup_maximize_pending = False
            if not closing:
                window.show()
            startup_hidden = False
        # A native notification may have been published before mode_ready.
        # Confirm the current state once startup can persist it.
        state = bridge.get_window_state()
        if state["native_state_confirmed"] and state["state"] in (
            "normal",
            "maximized",
        ):
            remember_mode(state["state"])

    if windows_native:
        from arknights_mower.utils.windows_frameless import (
            install_windows_frameless_resize,
        )

        def on_windows_layout_ready():
            nonlocal windows_layout_ready
            windows_layout_ready = True
            restore_startup_mode()

        install_windows_frameless_resize(
            window,
            WindowSize(width, height),
            min_size,
            on_ready=on_windows_layout_ready,
        )

    window.events.loaded += restore_startup_mode
    bridge.on_ready = restore_startup_mode

    def recv_msg():
        nonlocal closing
        while True:
            try:
                msg = child_conn.recv()
            except (EOFError, OSError):
                return
            if msg == "exit":
                closing = True
                bridge.close()
                return
            if isinstance(msg, tuple) and len(msg) == 2 and msg[0] == "title":
                window.set_title(window_title(instance_name, port, msg[1]))
                continue
            if msg == "title":
                window.set_title(window_title(instance_name, port))
                continue
            if msg == "show":
                if startup_hidden:
                    continue  # Startup reveals the window after restoring its mode.
                window.restore()
                window.show()
                continue
            if msg == "file":
                result = window.create_file_dialog(
                    dialog_type=webview.FileDialog.OPEN,
                )
            elif msg in ("folder", "simulator_folder"):
                from arknights_mower.utils.folder_dialog import choose_directory

                try:
                    if msg == "simulator_folder":
                        result = choose_directory(
                            window, title="选择模拟器安装目录", simulator=True
                        )
                    else:
                        result = choose_directory(window)
                except Exception:
                    from arknights_mower.utils.log import logger

                    logger.exception("打开目录选择窗口失败")
                    result = None
            if result is None:
                result = ""
            elif not isinstance(result, str):
                if len(result) == 0:
                    result = ""
                else:
                    result = result[0]
            child_conn.send(result)

    try:
        if not can_open():
            return
        Thread(target=recv_msg, daemon=True).start()
        webview.start(gui=backend if backend in ("gtk", "qt") else None)

        size = sanitize_window_size(width, height)
        if size is not None:
            ratio = ratio_from_window_size(WindowSize(*size))
            if ratio is not None:
                save_window_ratio(ratio)
        sys.exit()
    except Exception:
        from arknights_mower.utils.log import logger

        logger.exception("WebView 窗口启动失败，回退为浏览器打开")
        import webbrowser

        webbrowser.open(url)
    finally:
        bridge.dispose()


def close_child(process, connection=None):
    """Only reap a recorded child created by this process, once."""
    if process is None:
        return
    record = getattr(process, "_mower_cleanup", None)
    if record is None:
        if (
            getattr(process, "_parent_pid", None) != os.getpid()
            and getattr(process, "owner_pid", None) != os.getpid()
        ):
            return
        record = own_child(process, connection)
    record.close()


def close_channel(channel):
    if channel is not None:
        record = getattr(channel, "_mower_cleanup", None)
        if record is not None:
            record.close()


def own_channel(channel):
    from arknights_mower.utils.lifecycle import OwnedResource, Phase, shutdown

    if isinstance(getattr(channel, "_mower_cleanup", None), OwnedResource):
        return channel

    def close():
        # The queue feeder may have no reader left. Discard pending UI/log data.
        cancel = getattr(channel, "cancel_join_thread", None)
        if cancel is not None:
            cancel()
        channel.close()

    channel._mower_cleanup = shutdown.own_temporary(
        f"desktop channel {id(channel)}", close, Phase.CHANNEL
    )
    return channel


def own_child(process, connection=None):
    from threading import Thread

    from arknights_mower.utils.device.owned import close_process
    from arknights_mower.utils.lifecycle import OwnedResource, Phase, shutdown

    record = getattr(process, "_mower_cleanup", None)
    if isinstance(record, OwnedResource):
        return record

    pid = process.pid
    owner_pid = os.getpid()

    def close():
        if process.pid != pid or pid is None:
            return
        if connection is not None and process.is_alive():

            def notify():
                try:
                    connection.send("exit")
                except (BrokenPipeError, EOFError, OSError):
                    pass

            sender = Thread(target=notify, daemon=True)
            sender.start()
            sender.join(0.2)
        close_process(process, owner_pid, timeout=3)

    record = shutdown.own_temporary(
        f"desktop child {pid}:{id(process)}", close, Phase.UI
    )
    process._mower_cleanup = record
    return record


def start_desktop_child(kind, *args, log_queue=None, wait_for_startup=False):
    from arknights_mower.utils.desktop_process import run_with_parent_watch
    from arknights_mower.utils.lifecycle import shutdown

    if shutdown.closing:
        raise RuntimeError("Mower 正在退出，不能创建窗口或托盘")
    if sys.platform == "darwin":
        from arknights_mower.utils.desktop_process import start_worker

        process, parent = start_worker(kind, *args, log_queue=log_queue)
        own_channel(parent)
        own_child(process, parent if kind == "window" else None)
        return process, parent
    target = {
        "splash": splash_screen,
        "tray": start_tray,
        "window": webview_window,
    }[kind]
    if kind == "window":
        parent, child = mp.Pipe()
        args = (*args, log_queue, wait_for_startup)
    else:
        parent = child = mp.Queue()
    own_channel(parent)
    process = mp.Process(
        target=run_with_parent_watch, args=(target, child, *args), daemon=True
    )
    try:
        process.start()
        own_child(process, parent if kind == "window" else None)
    except BaseException:
        if process.pid is not None:
            close_child(process, parent if kind == "window" else None)
        close_channel(parent)
        raise
    finally:
        if kind == "window":
            child.close()
    return process, parent


def background_requested():
    return os.environ.get("MOWER_BACKGROUND") == "1"


def desktop_port(webview_conf, managed, restart_port="", manager_port=None):
    from arknights_mower.utils.network import get_new_port

    if restart_port:
        return int(restart_port)
    if managed:
        port = int(manager_port) if manager_port is not None else webview_conf.port
        return port or get_new_port()
    return (
        webview_conf.port
        if webview_conf.token and webview_conf.port
        else get_new_port()
    )


def run_desktop():
    from arknights_mower.utils.instance_supervisor import (
        INTENTIONAL_EXIT_CODE,
        INTENTIONAL_REASONS,
        child_exit,
    )
    from arknights_mower.utils.lifecycle import shutdown

    reason = "window"
    try:
        _run_desktop()
        reason = shutdown.reason or "window"
    except KeyboardInterrupt:
        reason = "ctrl_c"
    except BaseException:
        reason = "startup_failure"
        raise
    finally:
        exit_record_failed = False
        try:
            child_exit(reason)
        except Exception:
            from arknights_mower.utils.log import logger

            logger.exception("记录实例退出意图失败，继续完成资源关闭")
            exit_record_failed = reason in INTENTIONAL_REASONS
        finally:
            shutdown.close(reason)
        if exit_record_failed:
            # Preserve explicit closure even when its durable report cannot be
            # written. Ordinary native exit codes still count as unexpected.
            raise SystemExit(INTENTIONAL_EXIT_CODE)


def start_hud_local_server(app, instance_id, mower_port, name):
    from arknights_mower.utils.hud_local import start_hud_local_server as start

    return start(app, instance_id, mower_port, name)


def start_http_server(app, host, port):
    from threading import Thread

    from werkzeug.serving import WSGIRequestHandler, make_server

    from arknights_mower.utils.instance_supervisor import (
        HTTP_PROBE_PATH,
        HTTP_PROBE_USER_AGENT,
    )
    from arknights_mower.utils.lifecycle import Phase, shutdown
    from arknights_mower.utils.log import logger

    class RequestHandler(WSGIRequestHandler):
        def log_request(self, code="-", size="-"):
            # 启动 URL 含会话凭据；正常和非法请求都不记录原始请求行。
            try:
                status = int(code)
            except (TypeError, ValueError):
                return
            if (
                status == 403
                and self.client_address[0] == "127.0.0.1"
                and self.command == "GET"
                and self.path == HTTP_PROBE_PATH
                and self.headers.get("User-Agent") == HTTP_PROBE_USER_AGENT
                and "token" not in self.headers
            ):
                return
            if 400 <= status < 600:
                logger.debug("HTTP 请求完成，状态码 %s", status)

        def log(self, kind, message, *args):
            # 协议错误的参数也可能带原始 URL，不交给独立的 stderr 日志。
            logger.debug("HTTP 请求处理事件：%s", kind)

    http = make_server(host, port, app, threaded=True, request_handler=RequestHandler)
    worker = Thread(
        target=http.serve_forever, kwargs={"poll_interval": 0.2}, daemon=True
    )
    try:
        worker.start()
    except BaseException:
        http.server_close()
        raise

    def close():
        http.shutdown()
        http.server_close()
        worker.join(3)
        if worker.is_alive():
            raise TimeoutError("HTTP 服务线程未在退出预算内结束")

    shutdown.own(f"HTTP server {host}:{port}", close, Phase.SERVER)


def _run_desktop():
    from queue import Empty
    from threading import Event, Thread
    from time import monotonic, sleep

    from arknights_mower.utils import path
    from arknights_mower.utils import update_runtime as runtime
    from arknights_mower.utils.lifecycle import Phase, shutdown

    owner = runtime.read_json(runtime.state_dir() / "active/owner.json", {})
    if runtime.active_job() and os.environ.get("MOWER_RESTART_JOB") != owner.get("id"):
        sys.exit("软件更新或进程操作正在进行，请等待完成后启动 Mower")
    background = background_requested()
    managed = os.environ.get("MOWER_MANAGED") == "1"
    manager_owned = managed
    exit_if_webview_backend_missing()
    space = sys.argv[1] if len(sys.argv) >= 2 else None
    if space is not None and space.startswith("-"):
        # A CLI option (e.g. "-c") reached us via argv rather than a config-space
        # name. Spaces are always a filesystem path or data-dir label, which can
        # never start with "-" (Windows drive letter / POSIX "/"), so treat it as
        # absent instead of resolving "@app/..." under an "install/-c" directory.
        space = None
    path.global_space = space
    instance_name = sys.argv[2] if len(sys.argv) >= 3 else ""
    from arknights_mower.utils.log import (
        CHILD_LOG_CAPACITY,
        close_logging,
        close_mp_logging,
        close_screenshot_store,
        init_file_logging,
        logger,
        start_mp_listener,
    )

    # 文件日志只由主进程建立。子进程（webview_window 等）不调用 init_file_logging，
    # 否则它们经 title_version→resource_version import log.py 时会各自打开
    # runtime.log，Windows 上整点切换日志文件（os.rename 需独占）就会因多进程同时持有而失败。
    init_file_logging()
    shutdown.own("file and queue logging", close_logging, Phase.LOG)
    shutdown.own("screenshots", close_screenshot_store, Phase.SCREENSHOTS)
    splash_queue = None
    splash_process = None
    tray_process = None
    registration = runtime.RuntimeRegistration(
        "instance", space=path.global_space, name=instance_name
    )
    shutdown.own("runtime registration", registration.close, Phase.REGISTRATION)
    if not background:
        splash_process, splash_queue = start_desktop_child("splash")
        splash_queue.put({"type": "text", "data": "加载配置文件"})
    from arknights_mower.utils import config
    from arknights_mower.utils.config_backup import LocalConfigError, backup_lock
    from arknights_mower.utils.config_profiles import (
        ProfileConflict,
        check_generation,
        current_generation,
    )
    from arknights_mower.utils.network import desktop_listen_hosts, is_port_in_use

    with backup_lock:
        conf = config.conf
        try:
            startup_generation = current_generation()
        except (LocalConfigError, OSError):
            startup_generation = None
        resume_mode = os.environ.pop("MOWER_RESUME_MODE", "")
        if (
            os.environ.pop("MOWER_UPDATE_REPLAN", "") == "1"
            and os.environ.get("MOWER_RESTART_JOB")
            and os.environ.get("MOWER_RESUME_RUN") == "1"
        ):
            resume_mode = "3"
        resume_run = (
            bool(os.environ.get("MOWER_RESTART_JOB"))
            and os.environ.get("MOWER_RESUME_RUN") == "1"
        )
        resume = (
            resume_mode in ("0", "1", "3")
            or resume_run
            or (
                not os.environ.get("MOWER_RESTART_JOB")
                and resume_mode != "preserve"
                and conf.start_automatically
            )
        )
        start_type = (
            resume_mode
            if resume_mode in ("0", "1", "3")
            else "2"
            if resume_run
            else "0"
        )
        auto_resource = (
            config.updates_enabled
            and conf.resource_update.enable
            and conf.resource_update.auto_update
        )
    tray = conf.webview.tray or background or managed
    keep_running = tray or sys.platform == "darwin"
    # Keep the single file writer on every platform. macOS uses a pipe instead
    # of shared semaphores so closing GUI helpers leaves no resource tracker.
    mp_log_queue = None
    if not background or tray:
        if sys.platform == "darwin":
            from arknights_mower.utils.desktop_process import log_channel

            mp_log_queue = log_channel()
        else:
            mp_log_queue = mp.Queue(maxsize=CHILD_LOG_CAPACITY)
        own_channel(mp_log_queue)
        start_mp_listener(mp_log_queue)
        shutdown.own("child log listener", close_mp_logging, Phase.LOG_RELAY)
    import secrets

    token = conf.webview.token
    runtime_token = token or secrets.token_urlsafe(32)
    try:
        hosts = desktop_listen_hosts(path.get_path("@app/config"), token)
    except ValueError as error:
        logger.warning("%s 本次仅允许本机直连。", error)
        hosts = ("127.0.0.1",)
    host = hosts[-1]
    restart_port = os.environ.get("MOWER_RESTART_PORT", "")
    port = desktop_port(
        conf.webview, managed, restart_port, os.environ.pop("MOWER_MANAGER_PORT", None)
    )
    if is_port_in_use(port):
        raise RuntimeError(f"端口{port}已被占用，无法启动！")
    from hashlib import sha256

    registration.record.update(
        port=port,
        token_hash=sha256(runtime_token.encode()).hexdigest(),
        updates_enabled=config.updates_enabled,
    )
    registration.publish()
    url = f"http://127.0.0.1:{port}"
    url += f"?token={quote(runtime_token, safe='')}"

    def launch_window(*, wait_for_startup=False):
        return start_desktop_child(
            "window",
            path.global_space,
            instance_name,
            host,
            port,
            url,
            keep_running,
            log_queue=mp_log_queue,
            wait_for_startup=wait_for_startup,
        )

    config.webview_process = None
    config.parent_conn = None
    # The HTTP handlers must not use the command pipe before the child receives "open".
    prepared_window = (
        launch_window(wait_for_startup=True)
        if sys.platform == "win32" and not background
        else None
    )
    if splash_queue is not None:
        splash_queue.put({"type": "text", "data": "加载 Flask 依赖"})
    import server

    # Keep a session credential for protected APIs even when remote access is off.
    # Local log reads can use the loopback and same-origin boundary instead.
    server.app.token = runtime_token
    server.app.config["WEBVIEW_LOCAL_ONLY_NO_TOKEN"] = not token and host == "127.0.0.1"
    # Claim startup before serving pages, including cached frontend versions.
    server.app.config["DESKTOP_STARTUP_HANDLED"] = True
    server.register_shutdown(shutdown)
    from arknights_mower.utils.mower_relay.client import RelayClient

    relay = RelayClient(server.app)
    server.app.extensions["mower_relay"] = relay
    shutdown.own("Mower relay", relay.close, Phase.INTERRUPT)
    if registration.record.get("managed"):
        registration.relay_status = relay.status
    relay.start()

    registration.running = lambda: bool(
        server.mower_thread and server.mower_thread.is_alive()
    )
    startup_ready = Event()
    explicitly_stopped = os.environ.pop("MOWER_UPDATE_TASK_STOPPED", "") == "1"
    stop_order = os.environ.pop("MOWER_UPDATE_TASK_STOP_ORDER", "")
    if restart_job := os.environ.get("MOWER_RESTART_JOB"):
        restored = server._restore_scheduled_start(
            restart_job,
            startup_ready=startup_ready,
            stop_order=stop_order if explicitly_stopped else None,
        )
        if explicitly_stopped or restored:
            resume = False
    start_http_server(server.app, hosts[0], port)
    if len(hosts) == 2:
        try:
            start_http_server(server.app, host, port)
        except (OSError, SystemExit):
            # Werkzeug exits on bind errors. A disconnected adapter must not
            # trigger repeated supervisor restarts of a working local instance.
            logger.warning(
                "无法监听 %s:%s，本次仅允许本机直连。请检查网卡地址和端口后重启实例。",
                host,
                port,
            )
            host = hosts[0]
    registration.record["listen_host"] = host
    instance_path = path.get_path("@app", space=path.global_space).resolve()
    identity = sha256(
        (
            os.path.normcase(str(runtime.update_root().resolve()))
            + "\0"
            + os.path.normcase(str(instance_path))
        ).encode("utf-8")
    ).hexdigest()
    try:
        hud_service = start_hud_local_server(server.app, identity, port, instance_name)
    except (OSError, RuntimeError):
        logger.warning("本地 HUD 服务启动失败，Mower 将继续运行", exc_info=True)
    else:
        shutdown.own("local HUD server", hud_service.close, Phase.SERVER)
    ready_deadline = monotonic() + 15
    while not is_port_in_use(port):
        if shutdown.closing or monotonic() >= ready_deadline:
            raise TimeoutError("HTTP 服务未在启动预算内就绪")
        sleep(0.1)
    registration.record["ready"] = True
    registration.publish()
    from arknights_mower.utils import crash_recovery
    from arknights_mower.utils.instance_supervisor import child_ready

    child_ready(registration, desired_running=resume, start_type=start_type)
    crash_notice = crash_recovery.status()
    if crash_recovery.notice_path() is not None:
        recovery = crash_recovery.AutomaticRecovery(
            server._retry_after_process_crash,
            running=lambda: bool(
                server.mower_thread and server.mower_thread.is_alive()
            ),
            closing=lambda: shutdown.closing,
        )
        shutdown.own("automatic recovery", recovery.close, Phase.SIGNAL)
        recovery.start()
    tray_queue = None
    tray_retry_at = 0

    def close_tray():
        nonlocal tray_process, tray_queue
        close_child(tray_process)
        close_channel(tray_queue)
        tray_process = None
        tray_queue = None

    def ensure_tray():
        nonlocal tray_process, tray_queue, tray_retry_at
        if shutdown.closing:
            return
        if tray_process is not None and tray_process.is_alive():
            return
        close_tray()
        if monotonic() < tray_retry_at:
            return
        # A missing desktop backend must not cause a rapid restart loop.
        tray_retry_at = monotonic() + 5
        try:
            tray_process, tray_queue = start_desktop_child(
                "tray", instance_name or path.global_space, port, url
            )
        except OSError:
            from arknights_mower.utils.log import logger

            logger.exception("托盘启动失败，实例继续运行，稍后重试")

    if tray and not managed:
        ensure_tray()

    def open_window():
        close_child(config.webview_process)
        close_channel(config.parent_conn)
        config.webview_process, config.parent_conn = launch_window()

    if shutdown.closing:
        return
    if prepared_window is not None:
        process, connection = prepared_window
        try:
            connection.send("open")
        except (EOFError, OSError):
            # Preparation failed before HTTP became ready. Use the ordinary launch path once.
            close_child(process, connection)
            close_channel(connection)
            open_window()
        else:
            config.webview_process, config.parent_conn = prepared_window
    elif not background:
        open_window()
    close_child(splash_process)

    from arknights_mower.utils.software_update import request_auto_check

    if config.updates_enabled:
        try:
            request_auto_check()
        except PermissionError as error:
            logger.warning("启动时无法检查软件更新：%s", error)

    def startup_cancelled():
        if (
            registration.shutdown_requested()
            or shutdown.closing
            or config.stop_mower.is_set()
        ):
            return True
        try:
            check_generation(startup_generation, allow_legacy=False)
        except (ProfileConflict, LocalConfigError, OSError) as exc:
            logger.warning("启动时自动操作已取消：%s", exc)
            return True
        return False

    def resume_after_update():
        while not startup_cancelled() and runtime.active_job():
            if runtime.rolling_tasks_allowed():
                break
            sleep(0.5)
        if startup_cancelled():
            return
        with server.app.test_request_context(
            method="POST", headers={"token": runtime_token}, json={"background": True}
        ):
            if auto_resource and not runtime.rolling_tasks_allowed():
                try:
                    info = server.get_resource_version()
                    if info.get("update_available") is True:
                        with backup_lock:
                            if startup_cancelled():
                                return
                            server.install_resource()
                except Exception:
                    logger.exception("启动时自动更新资源失败")
                # A cached page or manual request can already own the install.
                if server.resource_update.running():
                    server.resource_update.thread.join()
        while resume and not crash_notice["active"] and not startup_cancelled():
            # Updates and task admission share this lock. Release both locks
            # before waiting so maintenance and explicit Stop can finish.
            with backup_lock, server.maa_maintenance_lock:
                if startup_cancelled():
                    return
                pending = [
                    job["thread"]
                    for job in (server.maa_update_job, server.maa_resource_update_job)
                    if server._job_running(job)
                ]
                if server.resource_update.running():
                    pending.append(server.resource_update.thread)
                if not pending:
                    with server.app.test_request_context(
                        method="GET", headers={"token": runtime_token}
                    ):
                        server.start(start_type, automatic=True)
                    return
            for thread in pending:
                while thread.is_alive():
                    if startup_cancelled():
                        return
                    thread.join(timeout=0.5)

    def complete_startup():
        try:
            resume_after_update()
        finally:
            startup_ready.set()

    startup_thread = None
    if resume and not crash_notice["active"] or auto_resource:
        startup_thread = Thread(target=complete_startup, daemon=True)
        startup_thread.start()
    else:
        startup_ready.set()
    from arknights_mower.utils.software_update import instance_idle, running_trade_order

    registration.running_trade_order = lambda: running_trade_order(server.mower_thread)

    registration.idle = lambda: bool(
        not shutdown.closing
        and not (startup_thread and startup_thread.is_alive())
        and instance_idle(server)
    )
    previous_shutdown_check = config.software_update_shutdown_requested
    config.software_update_shutdown_requested = (
        registration.automatic_shutdown_requested
    )
    shutdown.own(
        "automatic update shutdown request",
        lambda: setattr(
            config, "software_update_shutdown_requested", previous_shutdown_check
        ),
        Phase.SIGNAL,
    )
    was_idle = False
    manager_missing_since = None
    try:
        while not shutdown.closing:
            idle = registration.idle()
            if idle != was_idle:
                registration.publish()
                if idle and config.updates_enabled:
                    try:
                        request_auto_check()
                    except PermissionError as error:
                        logger.warning("空闲时无法检查软件更新：%s", error)
                was_idle = idle
            if registration.shutdown_requested():
                if (
                    registration.automatic_shutdown_requested() is True
                    and server.mower_thread
                    and server.mower_thread.is_alive()
                ):
                    sleep(0.5)
                    continue
                if (
                    server._job_running(server.maa_update_job)
                    or server._job_running(server.maa_resource_update_job)
                    or server.resource_update.running()
                ):
                    sleep(0.5)
                    continue
                update_job = registration.software_update_shutdown_job()
                if not runtime.claim_rolling_shutdown(registration, update_job):
                    sleep(0.5)
                    continue
                with server.app.test_request_context(headers={"token": runtime_token}):
                    stopped = (
                        server.stop(
                            user_requested=False,
                            for_update=bool(update_job),
                            force_restart=registration.force_restart_requested(
                                update_job
                            )
                            is True,
                        )
                        == "true"
                    )
                if stopped and registration.shutdown_requested():
                    if update_job:
                        server._shutdown_for_software_update(update_job)
                    else:
                        shutdown.request("runtime_request")
                    if shutdown.closing:
                        break
            if config.webview_process and not config.webview_process.is_alive():
                close_child(config.webview_process)
                config.webview_process = None
                if config.parent_conn is not None:
                    close_channel(config.parent_conn)
                    config.parent_conn = None
                if not keep_running:
                    break
            if manager_owned:
                if runtime.unified_managers():
                    manager_missing_since = None
                    if not managed:
                        close_tray()
                        managed = True
                elif manager_missing_since is None:
                    manager_missing_since = monotonic()
                elif managed and monotonic() - manager_missing_since >= 5:
                    # A closed or crashed manager must not strand an instance.
                    managed = False
            if tray and not managed:
                ensure_tray()
            messages = registration.take_commands()
            if tray_queue is not None:
                try:
                    messages.append(tray_queue.get(timeout=0.5))
                except Empty:
                    pass
                except (EOFError, OSError):
                    # A tray crash is not a user's request to close the instance.
                    close_tray()
                    tray_retry_at = monotonic() + 5
            else:
                sleep(0.5)
            for msg in messages:
                if msg == "toggle":
                    if config.webview_process and config.webview_process.is_alive():
                        close_child(config.webview_process, config.parent_conn)
                        config.webview_process = None
                        close_channel(config.parent_conn)
                        config.parent_conn = None
                    else:
                        open_window()
                elif msg == "browser":
                    import webbrowser

                    webbrowser.open(url)
                elif msg == "show":
                    if config.webview_process and config.webview_process.is_alive():
                        try:
                            config.parent_conn.send("show")
                            continue
                        except (EOFError, OSError):
                            pass
                    open_window()
            if "exit" in messages:
                shutdown.request("tray")
                break
    except KeyboardInterrupt:
        shutdown.request("ctrl_c")
        raise


# 启动器只保留 1 MB 诊断信息，超过上限就顺带把上一份改名为 launcher.log.1。
LAUNCHER_LOG_LIMIT = 1024 * 1024


def _launcher_failure_message(error):
    """拼装面向用户的启动失败提示；目录取实际数据目录，避免写死安装路径。"""
    try:
        from arknights_mower.utils.path import get_path

        directory = get_path("@app", space="")
    except BaseException:
        directory = "Mower 数据目录"
    return (
        f"无法启动 Mower：{error}\n\n"
        "常见原因：更新目录权限不足，或被杀毒/同步/备份软件占用；"
        "诊断信息已写入 tmp\\launcher.log\n\n"
        f"如持续失败，可先用管理员权限启动一次或修复 {directory} 目录权限"
    )


def report_launcher_failure(error):
    """把启动器异常落盘到 @app/tmp/launcher.log，并尽力弹出可操作的提示。

    冻结包的父进程 console=False、sys.stderr 为 None，而且有意不建立文件日志
    （文件日志只属于子进程，见 _run_desktop 里的说明），所以这里只用标准库自立
    门户：先写诊断文件，再用 ctypes 弹一个原生消息框。两件事都是 best-effort：
    兜底逻辑本身绝不能在异常处理器里再抛，否则用户只会看到 PyInstaller 弹窗。
    """
    import time
    import traceback

    try:
        from arknights_mower.utils.path import get_path

        path = get_path("@app/tmp/launcher.log", space="")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.stat().st_size > LAUNCHER_LOG_LIMIT:
                path.replace(path.with_name("launcher.log.1"))
        except OSError:
            # 还没有旧日志，或改名被占用时直接追加即可，诊断不该再制造异常。
            pass
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as stream:
            stream.write(
                f"[{timestamp}] 启动器异常：{type(error).__name__}: {error}\n"
                f"{traceback.format_exc()}\n"
            )
    except BaseException:
        # 落盘失败也要继续走到用户提示，绝不在异常处理器里再抛。
        pass
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            0, _launcher_failure_message(error), "Mower 启动失败", 0x10
        )
    except BaseException:
        # 没有桌面会话或 ctypes 不可用时静默放弃，诊断已留在 launcher.log 里。
        pass


if __name__ == "__main__":
    mp.freeze_support()
    if sys.argv[1:2] == ["--desktop-worker"]:
        from arknights_mower.utils.desktop_process import run_worker

        target = {
            "splash": splash_screen,
            "tray": start_tray,
            "window": webview_window,
        }[sys.argv[2]]
        run_worker(target, *sys.argv[3:])
    else:
        if sys.platform == "win32" and not _supervised_instance:
            from arknights_mower.utils.instance_supervisor import run_launcher

            try:
                sys.exit(run_launcher(sys.argv[1:]))
            except SystemExit:
                raise
            except BaseException as error:
                # 冻结包没有控制台，未捕获异常只会变成 PyInstaller 弹窗且零日志；
                # 这里兜住启动器分支，至少留下 traceback 和一条可操作提示。
                report_launcher_failure(error)
                sys.exit(1)
        if _supervised_instance:
            from arknights_mower.utils.instance_supervisor import (
                child_report,
                instance_lock,
            )

            with instance_lock(
                os.environ["MOWER_SUPERVISOR_DIRECTORY"], timeout=0, child=True
            ):
                child_report(started=True)
                run_desktop()
        else:
            run_desktop()
