"""Owned native touch worker lifecycle, replacing vendor and process I/O."""

import multiprocessing
import os
import unittest
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest

from arknights_mower.tests.device_mumu_frame_tests import NativeRenderer
from arknights_mower.utils import config
from arknights_mower.utils.config.conf import Conf
from arknights_mower.utils.device import device as device_module
from arknights_mower.utils.device.device import Device
from arknights_mower.utils.device.mumu12ipc.core import MuMu12IPC, MuMuIpcError
from arknights_mower.utils.device.mumu12ipc.input import MuMuInputSession, _input_worker
from arknights_mower.utils.device.touch_backend import TouchFailure


class MuMuInputSessionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.object(
                config,
                "conf",
                Conf(
                    device={
                        "preset_id": "windows.mumu12",
                        "installation_path": "MuMu",
                        "manager_path": "MuMu/MuMuManager.exe",
                        "instance_id": "3",
                        "game_package": "com.hypergryph.arknights",
                    }
                ),
            )
        )
        self.manager = self.enterContext(
            patch("arknights_mower.utils.device.mumu12ipc.input.run_command")
        )
        self.manager.return_value.stdout = "4.1.21"
        self.context = self.enterContext(
            patch(
                "arknights_mower.utils.device.mumu12ipc.input.multiprocessing.get_context"
            )
        ).return_value
        self.channel, self.child = MagicMock(), MagicMock()
        self.context.Pipe.return_value = self.channel, self.child
        self.process = self.context.Process.return_value
        self.process.pid = 123
        self.process.is_alive.return_value = False
        self.channel.poll.return_value = True
        self.channel.recv.return_value = ("ok", "", None)

    def session(self):
        result = MuMuInputSession(MagicMock(profile=config.conf.device))
        self.addCleanup(result.close)
        return result

    def test_worker_uses_the_verified_runtime_package(self):
        profile = config.conf.device.model_copy(
            update={"game_package": "com.hypergryph.arknights.bilibili"}
        )
        session = MuMuInputSession(MagicMock(profile=profile))
        self.addCleanup(session.close)
        self.assertEqual(
            self.context.Process.call_args.kwargs["args"][2], profile.game_package
        )
        self.assertEqual(config.conf.device.game_package, "com.hypergryph.arknights")

    def test_close_releases_owned_finished_worker_once_and_rejects_new_input(self):
        session = self.session()
        session.tap(20, 30, hold_time=0)
        self.assertEqual(
            self.channel.send.call_args_list[0].args, (("touch_down", (20, 30)),)
        )
        session.close()
        session.close()
        self.process.join.assert_called_once_with(timeout=1)
        self.process.terminate.assert_not_called()
        self.process.close.assert_called_once_with()
        self.channel.close.assert_called_once_with()
        self.child.close.assert_called_once_with()
        with self.assertRaisesRegex(MuMuIpcError, "关闭"):
            session.tap(20, 30)

    def test_clone_lookup_failure_does_not_replay_or_poison_the_next_gesture(self):
        profile = config.conf.device.model_copy(
            update={
                "mumu_app_index": 2,
                "touch_backend": "mumu_ipc",
                "screenshot_backend": "mumu_ipc",
            }
        )
        session = MuMuInputSession(SimpleNamespace(profile=profile))
        self.addCleanup(session.close)
        app = self.context.Process.call_args.kwargs["args"][2]
        self.assertEqual((app.index, app.package), (2, profile.game_package))
        self.channel.recv.return_value = ("not_sent", "分身显示屏不可用", -1)
        with self.assertRaises(MuMuIpcError) as raised:
            session.tap(20, 30)
        self.assertTrue(raised.exception.input_not_sent)
        self.channel.send.assert_called_once_with(("touch_down", (20, 30)))
        self.channel.recv.return_value = ("ok", "", None)
        session.tap(40, 50, hold_time=0)
        self.assertEqual(
            self.channel.send.call_args_list[1:],
            [
                call(("touch_down", (40, 50))),
                call(("touch_up", ())),
            ],
        )

    def device_with_input_session(self):
        profile = config.conf.device
        profile.screenshot_backend = profile.touch_backend = "mumu_ipc"
        device = object.__new__(Device)
        device.control = control = object.__new__(Device.Control)
        control.scrcpy = control.maatouch = None
        control.close = MagicMock()
        control.mumu12IPC = self.session()
        return device, control

    def test_device_reports_display_lookup_rejection_before_delivery(self):
        device, control = self.device_with_input_session()
        self.channel.recv.return_value = ("not_sent", "游戏显示屏不可用", -1)
        with self.assertRaises(TouchFailure) as caught:
            device.tap((20, 30))
        self.assertEqual(caught.exception.code, "touch_preparation_failed")
        self.assertFalse(caught.exception.delivery_unknown)
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.__cause__.return_code, -1)
        control.close.assert_not_called()
        self.channel.send.assert_called_once_with(("touch_down", (20, 30)))

    def test_device_still_reports_unknown_delivery_after_touch_down(self):
        device, control = self.device_with_input_session()
        self.channel.recv.side_effect = [
            ("ok", "", None),
            ("error", "touch_up failed: -5", -5),
        ]
        with self.assertRaises(TouchFailure) as caught:
            device.tap((40, 50))
        self.assertTrue(caught.exception.delivery_unknown)
        control.close.assert_called_once_with()
        self.assertEqual(
            self.channel.send.call_args_list,
            [
                call(("touch_down", (40, 50))),
                call(("touch_up", ())),
            ],
        )

    def test_worker_failure_keeps_native_code_and_prevents_replay(self):
        session = self.session()
        self.channel.recv.return_value = ("error", "touch_down failed: -5", -5)
        for _ in range(2):
            with self.assertRaises(MuMuIpcError) as raised:
                session.tap(20, 30)
            self.assertEqual(raised.exception.return_code, -5)
        self.channel.send.assert_called_once_with(("touch_down", (20, 30)))
        self.process.start.assert_called_once_with()

    def test_native_input_timeout_is_finite_and_never_replayed(self):
        session = self.session()
        self.channel.poll.return_value = False
        with patch("arknights_mower.utils.device.mumu12ipc.input.INPUT_TIMEOUT", 0.01):
            for _ in range(2):
                with self.assertRaisesRegex(TimeoutError, "结果未知"):
                    session.touch_down(20, 30)
        self.channel.send.assert_called_once_with(("touch_down", (20, 30)))

    def test_manager_query_has_finite_budget_and_invalid_version_starts_no_worker(self):
        self.manager.return_value.stdout = "invalid version"
        with self.assertRaises(ValueError):
            self.session()
        self.assertLessEqual(self.manager.call_args.kwargs["timeout"], 5)
        self.context.Process.assert_not_called()
        self.context.Pipe.assert_not_called()

    def test_initialization_failure_closes_owned_worker_and_cannot_send_input(self):
        self.channel.recv.return_value = ("error", "native connect failed", -2)
        with self.assertRaises(MuMuIpcError) as raised:
            self.session()
        self.assertEqual(raised.exception.return_code, -2)
        self.channel.send.assert_not_called()
        self.channel.close.assert_called_once_with()
        self.process.close.assert_called_once_with()

    def test_failed_process_construction_closes_both_pipe_ends(self):
        self.context.Process.side_effect = OSError("create failed")
        with self.assertRaisesRegex(OSError, "create failed"):
            self.session()
        self.child.close.assert_called_once_with()
        self.channel.close.assert_called_once_with()

    def test_failed_start_closes_unstarted_process_without_join_or_termination(self):
        self.process.start.side_effect = OSError("start failed")
        self.process.pid = None
        with self.assertRaisesRegex(OSError, "start failed"):
            self.session()
        self.process.close.assert_called_once_with()
        self.process.join.assert_not_called()
        self.process.terminate.assert_not_called()
        self.child.close.assert_called_once_with()
        self.channel.close.assert_called_once_with()

    def test_inherited_session_never_closes_foreign_process_or_pipe(self):
        session = self.session()
        with patch("os.getpid", return_value=os.getpid() + 1):
            session.close()
            with self.assertRaisesRegex(MuMuIpcError, "不属于"):
                session.tap(20, 30)
        self.process.join.assert_not_called()
        self.process.terminate.assert_not_called()
        self.process.close.assert_not_called()
        self.channel.close.assert_not_called()

    def test_close_interrupts_pending_native_reply_without_waiting_for_input_lock(self):
        session = self.session()
        polling = Event()

        def pending(timeout):
            polling.set()
            return False

        self.channel.poll.side_effect = pending
        errors = []

        def touch():
            try:
                session.tap(20, 30)
            except Exception as exc:
                errors.append(exc)

        worker = Thread(target=touch)
        worker.start()
        try:
            self.assertTrue(polling.wait(1))
            self.process.is_alive.return_value = True
            self.process.terminate.side_effect = lambda: setattr(
                self.process.is_alive, "return_value", False
            )
            session.interrupt()
            worker.join(1)
            self.assertFalse(worker.is_alive())
            self.process.join.assert_not_called()
            self.channel.close.assert_not_called()
            session.close()
        finally:
            worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.process.terminate.assert_called_once_with()
        self.process.kill.assert_not_called()
        self.channel.send.assert_called_once_with(("touch_down", (20, 30)))
        for join_call in self.process.join.call_args_list:
            self.assertLessEqual(join_call.kwargs["timeout"], 1)

    def test_close_interrupts_long_hold_without_sending_remaining_gesture(self):
        session = self.session()
        pressed = Event()
        self.channel.send.side_effect = lambda command: pressed.set()
        errors = []

        def tap():
            try:
                session.tap(20, 30, hold_time=60)
            except Exception as exc:
                errors.append(exc)

        worker = Thread(target=tap)
        worker.start()
        try:
            self.assertTrue(pressed.wait(1))
            session.close()
        finally:
            worker.join(1)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(errors), 1)
        self.channel.send.assert_called_once_with(("touch_down", (20, 30)))

    def test_failed_pipe_close_does_not_skip_process_cleanup_or_repeat(self):
        session = MuMuInputSession(MagicMock())
        self.channel.close.side_effect = OSError("pipe failed")
        for _ in range(2):
            with self.assertRaisesRegex(OSError, "pipe failed"):
                session.close()
        # A latched failure remains visible without retrying cleanup.
        self.channel.close.assert_called_once_with()
        self.process.close.assert_called_once_with()


class MuMuInputWorkerTests(unittest.TestCase):
    def run_worker(self, commands, *, version="4.1.21", result=0, displays=None):
        channel = MagicMock()
        channel.recv.side_effect = [*commands, EOFError()]
        dll = MagicMock()
        dll.nemu_connect.return_value = 7
        dll.nemu_get_display_id.return_value = 0
        dll.nemu_get_display_id.side_effect = displays
        dll.nemu_input_event_touch_down.return_value = result
        dll.nemu_input_event_touch_up.return_value = 0
        dll.nemu_input_event_finger_touch_down.return_value = 0
        dll.nemu_input_event_finger_touch_up.return_value = 0
        dll.nemu_input_event_key_down.return_value = 0
        dll.nemu_input_event_key_up.return_value = 0
        with (
            patch("ctypes.CDLL", return_value=dll),
            patch("arknights_mower.utils.device.mumu12ipc.core.logger"),
        ):
            _input_worker(
                "MuMu",
                "3",
                "com.hypergryph.arknights",
                tuple(int(value) for value in version.split(".")) >= (4, 1, 21),
                channel,
            )
        return dll, channel

    def test_worker_refreshes_display_between_gestures_only(self):
        dll, channel = self.run_worker(
            [
                ("touch_down", (10, 20)),
                ("touch_down", (30, 40)),
                ("touch_up", ()),
                ("key_down", (1,)),
                ("key_up", (1,)),
            ],
            displays=[-1, 0, 2, 4],
        )
        self.assertEqual(channel.send.call_count, 6)
        self.assertEqual(
            dll.nemu_input_event_touch_down.call_args_list,
            [call(7, 2, 10, 20), call(7, 2, 30, 40)],
        )
        dll.nemu_input_event_touch_up.assert_called_once_with(7, 2)
        dll.nemu_input_event_key_down.assert_called_once_with(7, 4, 1)
        dll.nemu_input_event_key_up.assert_called_once_with(7, 4, 1)

    def test_worker_keeps_display_until_last_finger_lifts(self):
        dll, _ = self.run_worker(
            [
                ("finger_touch_down", (0, 10, 20)),
                ("finger_touch_down", (1, 30, 40)),
                ("finger_touch_up", (0,)),
                ("finger_touch_down", (1, 50, 60)),
                ("finger_touch_up", (1,)),
                ("touch_down", (10, 20)),
                ("touch_up", ()),
            ],
            displays=[0, 2, 4],
        )
        self.assertEqual(
            dll.nemu_input_event_finger_touch_up.call_args_list,
            [call(7, 2, 0), call(7, 2, 1)],
        )
        dll.nemu_input_event_touch_up.assert_called_once_with(7, 4)

    def test_worker_does_not_send_input_to_desktop_when_game_display_disappears(self):
        dll, channel = self.run_worker(
            [("touch_down", (10, 20)), ("touch_down", (30, 40)), ("touch_up", ())],
            displays=[2, -1, 4],
        )
        status, _, code = channel.send.call_args_list[1].args[0]
        self.assertEqual((status, code), ("not_sent", -1))
        dll.nemu_input_event_touch_down.assert_called_once_with(7, 4, 30, 40)
        dll.nemu_input_event_touch_up.assert_called_once_with(7, 4)
        dll.nemu_disconnect.assert_called_once_with(7)

    def test_worker_delivers_native_back_key_down_and_up(self):
        dll, channel = self.run_worker([("key_down", (1,)), ("key_up", (1,))])
        dll.assert_has_calls(
            [
                call.nemu_input_event_key_down(7, 0, 1),
                call.nemu_input_event_key_up(7, 0, 1),
            ]
        )
        self.assertEqual(channel.send.call_args_list, [call(("ok", "", None))] * 3)
        dll.nemu_disconnect.assert_called_once_with(7)

    def test_worker_preserves_existing_native_coordinate_mapping(self):
        for version, expected in (
            ("4.1.21", (7, 0, 20, 30)),
            ("4.1.20", (7, 0, 1050, 20)),
        ):
            with self.subTest(version=version):
                dll, channel = self.run_worker(
                    [("touch_down", (20, 30)), ("touch_up", ())], version=version
                )
                dll.nemu_input_event_touch_down.assert_called_once_with(*expected)
                dll.nemu_input_event_touch_up.assert_called_once_with(7, 0)
                dll.nemu_disconnect.assert_called_once_with(7)
                self.assertEqual(channel.send.call_count, 3)
                channel.close.assert_called_once_with()

    def test_native_error_stops_input_and_releases_only_its_connection(self):
        dll, channel = self.run_worker(
            [("touch_down", (20, 30)), ("touch_up", ())], result=-5
        )
        self.assertEqual(
            channel.send.call_args.args[0], ("error", "touch_down failed: -5", -5)
        )
        dll.nemu_input_event_touch_up.assert_not_called()
        dll.nemu_disconnect.assert_called_once_with(7)
        channel.close.assert_called_once_with()


def test_clone_requires_new_screencap_after_display_change(monkeypatch):
    # 两个工作线程复用生产管道和共享帧，替代 Windows 子进程和原生调用。
    context = MagicMock()
    context.RawArray.side_effect = lambda kind, size: (kind * size)()
    workers = []

    def pipe():
        parent, child = multiprocessing.Pipe()
        return parent, SimpleNamespace(close=lambda: None, endpoint=child)

    def process(*, target, args, daemon):
        worker = Thread(
            target=target, args=(*args[:-1], args[-1].endpoint), daemon=daemon
        )
        workers.append(worker)
        return MagicMock(
            start=worker.start, join=worker.join, is_alive=worker.is_alive, pid=123
        )

    context.Pipe.side_effect = pipe
    context.Process.side_effect = process
    monkeypatch.setattr(multiprocessing, "get_context", lambda _: context)
    monkeypatch.setattr(device_module, "__system__", "windows")
    monkeypatch.setattr(device_module, "save_screenshot_frame", lambda *a, **kw: None)
    conf = Conf(
        performance_mode="high",
        screenshot_interval=0,
        device={
            "preset_id": "windows.mumu12",
            "instance_id": "3",
            "screenshot_backend": "mumu_ipc",
            "touch_backend": "mumu_ipc",
            "mumu_app_index": 2,
        },
    )
    monkeypatch.setattr(config, "conf", conf)
    monkeypatch.setattr(config, "stop_mower", Event())
    monkeypatch.setattr(config, "screenshot_avg", None)
    monkeypatch.setattr(config, "screenshot_count", 0)
    monkeypatch.setattr(config, "screenshot_time", config.screenshot_time)
    renderer = NativeRenderer(display=4)
    renderer.nemu_input_event_touch_down = MagicMock(return_value=0)
    renderer.nemu_input_event_touch_up = MagicMock(return_value=0)
    monkeypatch.setattr(
        MuMu12IPC, "_load_renderer", lambda ipc: setattr(ipc, "_dll", renderer)
    )
    device = object.__new__(Device)
    with patch("arknights_mower.utils.device.mumu12ipc.input.run_command") as manager:
        manager.return_value.stdout = "4.1.21"
        device.control = Device.Control(device)
    try:
        assert device.screencap().requested_at is not None
        renderer.display = 8
        device.rebuild_screenshot()
        device.capture_frame()  # 恢复探针不会把画面交给识别器。
        with pytest.raises(TouchFailure) as failure:
            device.tap((20, 30))
        assert failure.value.code == "touch_preparation_failed"
        assert not failure.value.delivery_unknown
        assert not failure.value.retryable
        assert "重新截图" in str(failure.value)
        device.resume_verified()
        renderer.display = 4
        with pytest.raises(TouchFailure):
            device.tap((21, 31))
        renderer.nemu_input_event_touch_down.assert_not_called()
        renderer.nemu_input_event_touch_up.assert_not_called()

        device.resume_verified()
        renderer.display = 8
        device.screencap()
        device.tap((40, 50))
        renderer.nemu_input_event_touch_down.assert_called_once_with(7, 8, 40, 50)
        renderer.nemu_input_event_touch_up.assert_called_once_with(7, 8)

        # 按住期间换屏，新截图只影响下一次手势。
        renderer.nemu_input_event_touch_down.side_effect = lambda *args: (
            setattr(renderer, "display", 9) or 0
        )
        device.swipe_ext([(1, 1), (31, 31)], [0], up_wait=0, capture=True)
        assert {
            c.args[1] for c in renderer.nemu_input_event_touch_down.call_args_list
        } == {8}
        renderer.nemu_input_event_touch_up.assert_called_with(7, 8)
        device.tap((60, 70))
        renderer.nemu_input_event_touch_down.assert_called_with(7, 9, 60, 70)
    finally:
        device.control.close()
        device.rebuild_screenshot()
    assert all(not worker.is_alive() for worker in workers)


if __name__ == "__main__":
    unittest.main()
