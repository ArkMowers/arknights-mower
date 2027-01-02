"""按实例记忆桌面窗口位置的回归用例。

窗口位置保存在各实例自己的 ``config/gui.yml`` 中，位置是窗口还原状态下
左上角的物理像素坐标。Windows 端在初始化时恢复该坐标并校验可见性，
在拖动/缩放结束和关闭时回写，最大化或最小化不覆盖它。
"""

import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from arknights_mower.utils.window_shell import WindowRatio

HWND = 0x1234
MONITOR = 0x5678


class TestWindowPositionStorage(unittest.TestCase):
    def setUp(self):
        from arknights_mower.utils.config import gui

        self.gui = gui
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "config" / "gui.yml"
        self.enterContext(patch.object(gui, "gui_path", self.path))

    def write_position(self, raw: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(raw, encoding="utf-8")

    def test_missing_file_returns_none_without_creating_it(self):
        self.assertIsNone(self.gui.load_window_position())
        self.assertFalse(self.path.exists())

    def test_roundtrip_keeps_negative_coordinates_and_other_window_fields(self):
        self.gui.save_window_ratio(WindowRatio(0.566, 0.607))
        self.gui.save_window_mode("maximized")
        self.gui.save_window_position(-1920, 140)

        self.assertEqual(self.gui.load_window_position(), (-1920, 140))
        self.assertEqual(self.gui.load_window_ratio(), WindowRatio(0.566, 0.607))
        self.assertEqual(self.gui.load_window_mode(), "maximized")

        data = self.gui.read_gui_data()
        self.assertEqual(data["window_position"], {"x": -1920, "y": 140})

    def test_rejects_non_integer_and_out_of_range_values_on_save(self):
        for position in (("1", 2), (1.5, 2), (True, 2), (10**7, 0), (-(10**7), 0)):
            with self.subTest(position=position):
                with self.assertRaises(ValueError):
                    self.gui.save_window_position(*position)

    def test_ignores_invalid_stored_values(self):
        for raw in (
            "window_position:\n  x: '1'\n  y: 2\n",
            "window_position:\n  x: true\n  y: 2\n",
            "window_position:\n  x: 1000001\n  y: 0\n",
            "window_position: [1, 2]\n",
            "window_position:\n",
            "{broken",
        ):
            with self.subTest(raw=raw):
                self.write_position(raw)
                self.assertIsNone(self.gui.load_window_position())


@unittest.skipUnless(os.name == "nt", "窗口位置记忆只在 Windows 原生窗口上生效")
class TestWindowPositionMemory(unittest.TestCase):
    def setUp(self):
        from arknights_mower.utils import windows_frameless
        from arknights_mower.utils.config import gui

        self.module = windows_frameless
        self.window = SimpleNamespace(uid="offline-window-position-test")
        self.user32 = Mock()
        self.user32.GetWindowLongPtrW.return_value = 1
        self.user32.SetWindowLongPtrW.return_value = 1
        self.user32.CallWindowProcW.return_value = 1
        self.user32.IsZoomed.return_value = False
        self.user32.IsIconic.return_value = False
        self.user32.SetWindowPos.return_value = True
        self.user32.PostMessageW.return_value = True
        self.user32.GetDpiForWindow = None
        self.user32.GetSystemMetrics.side_effect = lambda metric: 8
        self.applied_rect = (100, 100, 1300, 900)
        self.user32.GetWindowRect.side_effect = self._get_window_rect
        self.user32.MonitorFromRect.return_value = MONITOR
        self.monitor_rect = (-1920, 0, 0, 1080)
        self.work_rect: tuple[int, int, int, int] | None = None
        self.user32.GetMonitorInfoW.side_effect = self._get_monitor_info

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name, value in (
            ("_winforms_hwnd", lambda window: HWND),
            ("_winforms_window", lambda window: Mock()),
            ("_user32", lambda: self.user32),
            ("_apply_dwm_window_chrome", Mock()),
            ("window_dpi_scale", lambda hwnd: 1.0),
        ):
            self.stack.enter_context(patch.object(self.module, name, value))
        self.stack.enter_context(patch.dict(self.module._hooks, clear=True))
        self.load = self.stack.enter_context(
            patch.object(gui, "load_window_position", return_value=None)
        )
        self.save = self.stack.enter_context(patch.object(gui, "save_window_position"))

    def _get_window_rect(self, hwnd, pointer):
        rect = pointer._obj
        rect.left, rect.top, rect.right, rect.bottom = self.applied_rect
        return True

    def _get_monitor_info(self, monitor, pointer):
        info = pointer._obj
        left, top, right, bottom = self.monitor_rect
        info.rcMonitor.left, info.rcMonitor.top = left, top
        info.rcMonitor.right, info.rcMonitor.bottom = right, bottom
        work_left, work_top, work_right, work_bottom = (
            self.work_rect or self.monitor_rect
        )
        info.rcWork.left, info.rcWork.top = work_left, work_top
        info.rcWork.right, info.rcWork.bottom = work_right, work_bottom
        return True

    def install(self):
        self.module._install_hook(
            self.window,
            self.module.WindowSize(1200, 800),
            self.module.WindowSize(600, 400),
        )
        return self.module._hooks[self.window.uid][0]

    def applied_geometry(self):
        args = self.user32.SetWindowPos.call_args.args
        return args[2:6]

    def test_restores_saved_position_when_it_is_still_visible(self):
        self.load.return_value = (-1920, 100)

        self.install()

        self.assertEqual(self.applied_geometry(), (-1920, 100, 1200, 800))
        self.assertEqual(self.user32.MonitorFromRect.call_count, 1)

    def test_centres_when_saved_position_is_off_screen(self):
        self.load.return_value = (5000, 5000)
        self.user32.MonitorFromRect.return_value = 0

        self.install()

        self.assertEqual(self.applied_geometry(), (100, 100, 1200, 800))

    def test_rejects_position_whose_visible_area_is_too_small(self):
        self.load.return_value = (-90, 100)

        self.install()

        self.assertEqual(self.applied_geometry(), (100, 100, 1200, 800))

    def test_rejects_position_with_title_bar_above_the_work_area(self):
        # The frame still overlaps the monitor by 48 pixels, but the title bar
        # is entirely above the screen, as after removing a monitor on top.
        self.monitor_rect = (0, 0, 1920, 1080)
        self.load.return_value = (200, -752)

        self.install()

        self.assertEqual(self.applied_geometry(), (100, 100, 1200, 800))

    def test_rejects_position_hidden_behind_the_taskbar(self):
        # The frame touches the monitor, but its title bar sits in the
        # taskbar area excluded from the work area.
        self.monitor_rect = (0, 0, 1920, 1080)
        self.work_rect = (0, 0, 1920, 1032)
        self.load.return_value = (200, 1032)

        self.install()

        self.assertEqual(self.applied_geometry(), (100, 100, 1200, 800))

    def test_restores_partially_offscreen_position_with_draggable_title_bar(self):
        self.monitor_rect = (0, 0, 1920, 1080)
        self.load.return_value = (-600, 100)

        self.install()

        self.assertEqual(self.applied_geometry(), (-600, 100, 1200, 800))

    def test_centres_when_monitor_bounds_are_unavailable(self):
        self.load.return_value = (-1920, 100)
        self.user32.GetMonitorInfoW.side_effect = None
        self.user32.GetMonitorInfoW.return_value = False

        self.install()

        self.assertEqual(self.applied_geometry(), (100, 100, 1200, 800))

    def test_saves_restored_position_after_a_move(self):
        callback = self.install()
        self.save.assert_not_called()

        self.applied_rect = (333, 222, 1533, 1022)
        callback(HWND, 0x0047, 0, 0)  # WM_WINDOWPOSCHANGED
        callback(HWND, 0x0232, 0, 0)  # WM_EXITSIZEMOVE
        self.save.assert_called_once_with(333, 222)

        callback(HWND, 0x0232, 0, 0)
        self.save.assert_called_once_with(333, 222)

    def test_maximized_close_keeps_the_restored_position(self):
        callback = self.install()

        callback(HWND, 0x0005, 2, 0)  # WM_SIZE, SIZE_MAXIMIZED
        self.user32.IsZoomed.return_value = True
        self.applied_rect = (0, 0, 1920, 1080)
        callback(HWND, 0x0047, 0, 0)  # WM_WINDOWPOSCHANGED while zoomed
        callback(HWND, 0x0082, 0, 0)  # WM_NCDESTROY

        self.save.assert_called_once_with(100, 100)

    def test_skips_rewriting_the_restored_position(self):
        self.applied_rect = (-1920, 100, -720, 900)
        self.load.return_value = (-1920, 100)
        callback = self.install()

        callback(HWND, 0x0047, 0, 0)
        callback(HWND, 0x0082, 0, 0)

        self.save.assert_not_called()

    def test_maximized_startup_restores_the_normal_rect_on_restore(self):
        self.user32.IsZoomed.return_value = True

        callback = self.install()
        self.user32.PostMessageW.assert_not_called()

        self.user32.IsZoomed.return_value = False
        self.applied_rect = (0, 0, 1920, 1080)
        callback(HWND, 0x0005, 0, 0)  # WM_SIZE, SIZE_RESTORED
        self.user32.PostMessageW.assert_called_once_with(HWND, 0x8001, 0, 0)

        self.applied_rect = (100, 100, 1300, 900)
        callback(HWND, 0x8001, 0, 0)  # WM_APP + 1 restoring the normal rect
        self.assertEqual(self.applied_geometry(), (100, 100, 1200, 800))


if __name__ == "__main__":
    unittest.main()
