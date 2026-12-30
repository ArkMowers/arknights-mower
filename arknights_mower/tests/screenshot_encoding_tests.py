"""JPEG color compatibility and native process failure containment, offline."""

import gc
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
import weakref
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from arknights_mower.tests.screenshot_pipeline_tests import wait_until
from arknights_mower.utils import jpeg_worker, screenshot_encoding
from arknights_mower.utils.jpeg_codec import MAX_RAW_BYTES, encode_jpeg, frame_shape
from arknights_mower.utils.jpeg_process import launch_jpeg_process
from arknights_mower.utils.jpeg_worker import MAPPING_BYTES
from arknights_mower.utils.screenshot import ScreenshotStore
from arknights_mower.utils.screenshot_encoding import ScreenshotEncoding, worker_command


def windows_mapping_exists(name):
    from multiprocessing.shared_memory import SharedMemory

    try:
        shared = SharedMemory(name=name)
    except FileNotFoundError:
        return False
    shared.close()
    return True


class WorkerCommands:
    def __init__(self, first_mode):
        self.first_mode = first_mode
        self.calls = 0

    def __call__(self, mapping, port, token):
        self.calls += 1
        self.mapping = mapping
        mode = self.first_mode if self.calls == 1 else "lean"
        return [
            sys.executable,
            "-m",
            "arknights_mower.tests.jpeg_worker_fixtures",
            mode,
            str(mapping),
            str(port),
            token,
        ]


class JpegCodecTests(unittest.TestCase):
    def test_rgb_strided_readonly_and_gray_images_keep_dimensions_and_colors(self):
        rgb = np.full((64, 96, 3), (255, 0, 0), np.uint8)
        rgb[:, 48:] = (0, 0, 255)
        rgb.flags.writeable = False
        before = rgb.copy()
        for source in (rgb, rgb[:, ::2]):
            with (
                self.subTest(shape=source.shape),
                Image.open(BytesIO(encode_jpeg(source))) as image,
            ):
                decoded = np.array(image)
                self.assertEqual(image.size, (source.shape[1], source.shape[0]))
                self.assertLess(
                    np.abs(decoded[32, 5].astype(int) - (255, 0, 0)).max(), 5
                )
                self.assertLess(
                    np.abs(decoded[32, -5].astype(int) - (0, 0, 255)).max(), 5
                )
        np.testing.assert_array_equal(rgb, before)
        gray = np.full((32, 48), 127, np.uint8)
        with Image.open(BytesIO(encode_jpeg(gray))) as image:
            self.assertEqual(image.mode, "L")
            self.assertEqual(image.size, (48, 32))
            self.assertEqual(image.getpixel((10, 10)), 127)

    def test_public_encoder_and_email_attachment_do_not_call_opencv(self):
        from arknights_mower.utils import config
        from arknights_mower.utils.email import Email
        from arknights_mower.utils.image import img2bytes

        rgb = np.full((32, 48, 3), (220, 30, 10), np.uint8)
        conf = SimpleNamespace(
            account="sender@example.invalid",
            pass_code="test-password",
            recipient=["recipient@example.invalid"],
            custom_smtp_server=SimpleNamespace(enable=False),
        )
        with (
            patch("cv2.cvtColor", side_effect=AssertionError("OpenCV JPEG conversion")),
            patch("cv2.imencode", side_effect=AssertionError("OpenCV JPEG encoding")),
            patch.object(config, "conf", conf),
        ):
            encoded = img2bytes(rgb)
            email = Email("body", "subject", rgb)
        self.assertIsInstance(encoded, np.ndarray)
        self.assertEqual(encoded.dtype, np.uint8)
        attachment = next(
            part for part in email.msg.walk() if part.get_content_type() == "image/jpeg"
        )
        self.assertEqual(attachment.get_payload(decode=True), encoded.tobytes())

    def test_public_encoder_keeps_large_image_compatibility(self):
        rgb = np.zeros((1081, 1920, 3), np.uint8)
        with Image.open(BytesIO(encode_jpeg(rgb))) as image:
            self.assertEqual(image.size, (1920, 1081))


class ScreenshotEncodingTests(unittest.TestCase):
    def setUp(self):
        self.children = []

    def start_process(self, *args, **kwargs):
        child = launch_jpeg_process(*args, **kwargs)
        self.children.append(child)
        return child

    def bank(self, *, mode="lean", timeout=2, **options):
        commands = WorkerCommands(mode)
        bank = ScreenshotEncoding(
            timeout=timeout,
            process_factory=self.start_process,
            command_factory=commands,
            **options,
        )
        self.addCleanup(bank.close)
        return bank, commands

    @staticmethod
    def rgb():
        return np.full((32, 48, 3), (255, 0, 0), np.uint8)

    def test_real_lean_worker_reuses_one_child_for_rgb_strided_and_gray(self):
        bank, commands = self.bank()
        rgb = self.rgb()
        rgb.flags.writeable = False
        gray = np.full((32, 48), 127, np.uint8)
        for source in (rgb, rgb[:, ::2], gray, rgb):
            encoded = bank.encode(source)
            self.assertEqual(encoded, encode_jpeg(source))
            with Image.open(BytesIO(encoded)) as image:
                self.assertEqual(image.size, (source.shape[1], source.shape[0]))
                if source.ndim == 2:
                    self.assertEqual(image.getpixel((5, 5)), 127)
                else:
                    self.assertGreater(image.getpixel((5, 5))[0], 250)
        self.assertEqual(commands.calls, 1)
        self.assertEqual(len(self.children), 1)
        bank.close()
        self.assertTrue(all(child.poll() is not None for child in self.children))
        with self.assertRaises(RuntimeError):
            bank.encode(rgb)

    def test_fragmented_reply_shares_one_receive_deadline(self):
        reply = jpeg_worker.RESPONSE.pack(0, 1)

        def receive(deadline):
            # Bytes arrive at ticks 0, 3, 6, 9 and 12 even if recv renews its timeout.
            now = 0
            channel = Mock()

            def recv(size):
                nonlocal now
                index = len(reply) - size
                arrival = 3 * index
                if arrival - now > channel.settimeout.call_args.args[0]:
                    raise TimeoutError("offline socket timeout")
                now = arrival
                return reply[index : index + 1]

            channel.recv.side_effect = recv
            clock = SimpleNamespace(monotonic=lambda: now)
            with patch.object(jpeg_worker, "time", clock):
                return jpeg_worker.receive_exact(channel, len(reply), deadline=deadline)

        self.assertEqual(receive(13), reply)
        with self.assertRaisesRegex(TimeoutError, "offline socket timeout"):
            receive(10)

    @unittest.skipUnless(
        sys.platform == "win32" or hasattr(os, "memfd_create"),
        "in-memory JPEG transport",
    )
    def test_full_frame_preview_without_history_needs_no_scratch_files(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = ScreenshotStore(root, lambda: 0, logger=Mock())
            rgb = np.full((1080, 1920, 3), (20, 50, 100), np.uint8)
            try:
                with patch("arknights_mower.utils.path._data_dir", root):
                    store.start()
                    name = store.submit_frame(rgb)
                    wait_until(lambda: store.stats()["pending_count"] == 0)
                    self.assertEqual(store.latest().filename, name)
                    self.assertEqual(store.latest().data, encode_jpeg(rgb))
                    self.assertEqual(store.stats()["encode_worker_count"], 1)
                    self.assertEqual(list(root.rglob("*")), [])
            finally:
                store.close()

    def test_real_child_exit_hang_error_partial_and_oversized_reply_recover_next_frame(
        self,
    ):
        read = screenshot_encoding.receive_exact
        read_timeouts = []

        def receive(*args, **kwargs):
            try:
                return read(*args, **kwargs)
            except TimeoutError as exc:
                read_timeouts.append(exc)
                raise

        for mode, error, message in (
            ("exit", (EOFError, ConnectionError), ""),
            ("hang", TimeoutError, ""),
            ("error", RuntimeError, "offline allocation failure"),
            ("partial", TimeoutError, ""),
            ("dribble", TimeoutError, ""),
            ("oversized", ValueError, "JPEG 编码结果为空或超过单帧上限"),
            ("bad_jpeg", ValueError, "截图编码工作进程返回无效图片"),
            ("startup_exit", RuntimeError, "截图编码工作进程在启动时退出"),
            ("slow_start", TimeoutError, "截图编码超过执行预算"),
        ):
            with self.subTest(mode=mode):
                budget = 0.6 if mode == "dribble" else 1.5
                bank, commands = self.bank(mode=mode, timeout=budget)
                frame = self.rgb()
                read_timeouts.clear()
                with (
                    patch.object(screenshot_encoding, "receive_exact", receive),
                    self.assertRaisesRegex(error, message) as failed,
                ):
                    # Time cold start through disposal, outside unittest traceback cleanup.
                    started = time.monotonic()
                    try:
                        bank.encode(frame)
                    finally:
                        elapsed = time.monotonic() - started
                self.assertLess(elapsed, budget + 0.25)
                if mode in ("hang", "partial", "dribble"):
                    # A later budget check must not mask a completed late read.
                    self.assertEqual(read_timeouts, [failed.exception])
                if mode == "dribble":
                    self.assertGreaterEqual(
                        elapsed, budget - screenshot_encoding.REAP_TIMEOUT
                    )
                self.assertFalse(getattr(failed.exception, "__notes__", ()))
                self.assertIsNone(bank._slots[0]._mapping)
                self.assertEqual(commands.calls, 1)
                if sys.platform == "win32":
                    self.assertFalse(windows_mapping_exists(commands.mapping))
                self.assertTrue(
                    all(child.poll() is not None for child in self.children)
                )
                for slot in bank._slots:
                    slot.timeout = 3
                with Image.open(BytesIO(bank.encode(self.rgb()))) as image:
                    self.assertEqual(image.size, (48, 32))
                self.assertEqual(commands.calls, 2)
                bank.close()
                self.assertTrue(
                    all(child.poll() is not None for child in self.children)
                )

    def test_start_failure_cleans_mapping_and_later_frame_can_start(self):
        calls = []

        def launch(command, **kwargs):
            calls.append(command)
            if len(calls) == 1:
                raise OSError("offline process creation failure")
            return self.start_process(command, **kwargs)

        bank = ScreenshotEncoding(process_factory=launch)
        self.addCleanup(bank.close)
        with self.assertRaises(OSError):
            bank.encode(self.rgb())
        if sys.platform == "win32":
            self.assertFalse(windows_mapping_exists(calls[0][-3]))
        self.assertIsNone(bank._slots[0]._mapping)
        self.assertTrue(bank.encode(self.rgb()).startswith(b"\xff\xd8"))

    def test_cleanup_failure_retains_child_ownership_and_prevents_replacement(self):
        child = Mock(pid=123, returncode=None)
        child.poll.side_effect = lambda: child.returncode
        child.kill.side_effect = OSError("offline kill failure")
        launch = Mock(return_value=child)
        bank = ScreenshotEncoding(process_factory=launch, timeout=0.2)
        try:
            with self.assertRaises(TimeoutError) as failed:
                bank.encode(self.rgb())
            self.assertTrue(failed.exception.__notes__)
            self.assertEqual(bank.remaining_workers(), [123])
            with self.assertRaisesRegex(RuntimeError, "尚未退出"):
                bank.encode(self.rgb())
            launch.assert_called_once()
            self.assertEqual(bank.remaining_workers(), [123])
        finally:
            child.returncode = 1
            bank.close()
        self.assertEqual(bank.remaining_workers(), [])

    def test_inherited_bank_never_closes_another_process_owned_children(self):
        bank, _ = self.bank()
        child = Mock(pid=123)
        child.poll.return_value = None
        bank._slots[0]._process = child
        with patch(
            "arknights_mower.utils.screenshot_encoding.os.getpid",
            return_value=bank._slots[0].owner_pid + 1,
        ):
            bank.close()
            with self.assertRaises(RuntimeError):
                bank.encode(self.rgb())
            self.assertEqual(bank.remaining_workers(), [])
        child.kill.assert_not_called()
        child.poll.return_value = 0
        bank.close()

    def test_two_slots_preserve_preview_while_history_child_hangs(self):
        bank, commands = self.bank(mode="hang", timeout=5)
        errors = []
        finished = Event()

        def history():
            try:
                bank.encode(self.rgb())
            except Exception as exc:
                errors.append(exc)
            finally:
                finished.set()

        thread = Thread(target=history)
        thread.start()
        wait_until(lambda: bank._slots[0]._channel is not None)
        result = bank.encode(self.rgb(), preview=True)
        self.assertTrue(result.startswith(b"\xff\xd8"))
        self.assertFalse(finished.is_set())
        self.assertEqual(commands.calls, 2)
        self.assertEqual(len(self.children), 2)
        bank.close()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertTrue(all(child.poll() is not None for child in self.children))

    def test_sequential_history_and_preview_need_only_one_child(self):
        bank, commands = self.bank()
        for preview in (False, True, False, True):
            self.assertTrue(
                bank.encode(self.rgb(), preview=preview).startswith(b"\xff\xd8")
            )
        self.assertEqual(commands.calls, 1)
        self.assertEqual(len(bank.remaining_workers()), 1)
        self.assertIsNone(bank._slots[1]._process)

    def test_idle_primary_releases_worker_without_losing_preview(self):
        bank, commands = self.bank(primary_idle_timeout=0.25)
        with tempfile.TemporaryDirectory() as folder:
            store = ScreenshotStore(Path(folder), lambda: 0, logger=Mock())
            store._encoding_workers = bank
            try:
                store.start()
                first = store.submit_frame(self.rgb())
                wait_until(
                    lambda: (
                        store.latest() is not None and store.latest().filename == first
                    )
                )
                latest = store.latest()
                primary = self.children[0]
                mapping = bank._slots[0]._mapping
                self.assertIsNotNone(mapping)
                wait_until(lambda: bank._slots[0]._mapping is None)
                self.assertIsNotNone(primary.poll())
                self.assertTrue(mapping.closed)
                self.assertEqual(bank.remaining_workers(), [])
                self.assertIs(store.latest(), latest)

                second = store.submit_frame(self.rgb())
                wait_until(lambda: store.latest().filename == second)
                self.assertEqual(store.latest().data, latest.data)
                self.assertEqual(commands.calls, 2)
                self.assertNotEqual(self.children[-1].pid, primary.pid)
            finally:
                result = store.close()
                self.assertEqual(result["remaining_threads"], [])
                self.assertEqual(bank.remaining_workers(), [])

    def test_first_encode_respects_deadline_when_reaper_start_is_busy(self):
        bank, commands = self.bank()
        finished = Event()
        errors = []

        def encode():
            try:
                bank.encode(self.rgb(), deadline=time.monotonic() + 0.05)
            except Exception as exc:
                errors.append(exc)
            finally:
                finished.set()

        thread = Thread(target=encode)
        try:
            with bank._reaper_lock:
                thread.start()
                self.assertTrue(finished.wait(1))
        finally:
            thread.join(1)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], TimeoutError)
        self.assertEqual(commands.calls, 0)

    def test_idle_auxiliary_is_reaped_without_new_frames_and_restarts_on_demand(self):
        bank, commands = self.bank(mode="hang", timeout=5, auxiliary_idle_timeout=0.1)
        errors = []

        def history():
            try:
                bank.encode(self.rgb())
            except Exception as exc:
                errors.append(exc)

        thread = Thread(target=history)
        thread.start()
        try:
            wait_until(lambda: bank._slots[0]._channel is not None)
            bank.encode(self.rgb(), preview=True)
            auxiliary = self.children[-1]
            mapping = bank._slots[1]._mapping
            wait_until(lambda: bank._slots[1]._mapping is None)
            self.assertIsNone(bank._slots[1]._process)
            self.assertIsNotNone(auxiliary.poll())
            self.assertTrue(mapping.closed)
            self.assertTrue(thread.is_alive())
            self.assertEqual(len(bank.remaining_workers()), 1)
            self.assertTrue(
                bank.encode(self.rgb(), preview=True).startswith(b"\xff\xd8")
            )
            self.assertEqual(commands.calls, 3)
            self.assertNotEqual(auxiliary.pid, self.children[-1].pid)
        finally:
            bank.close()
            thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertTrue(all(child.poll() is not None for child in self.children))

    def test_idle_reaper_does_not_interrupt_active_frames(self):
        def command(path, port, token):
            return [
                sys.executable,
                "-m",
                "arknights_mower.tests.jpeg_worker_fixtures",
                "hang",
                str(path),
                str(port),
                token,
            ]

        bank = ScreenshotEncoding(
            timeout=5,
            primary_idle_timeout=0.05,
            auxiliary_idle_timeout=0.05,
            process_factory=self.start_process,
            command_factory=command,
        )
        self.addCleanup(bank.close)
        errors = []

        def encode(preview):
            try:
                bank.encode(self.rgb(), preview=preview)
            except Exception as exc:
                errors.append(exc)

        history = Thread(target=encode, args=(False,))
        preview = Thread(target=encode, args=(True,))
        history.start()
        try:
            wait_until(lambda: bank._slots[0]._channel is not None)
            preview.start()
            wait_until(lambda: bank._slots[1]._channel is not None)
            primary = bank._slots[0]._process
            auxiliary = bank._slots[1]._process
            Event().wait(0.2)
            self.assertTrue(history.is_alive())
            self.assertTrue(preview.is_alive())
            self.assertIsNone(primary.poll())
            self.assertIsNone(auxiliary.poll())
            self.assertEqual(len(bank.remaining_workers()), 2)
        finally:
            bank.close()
            history.join(1)
            if preview.ident is not None:
                preview.join(1)
        self.assertFalse(history.is_alive())
        self.assertFalse(preview.is_alive())
        self.assertEqual(len(errors), 2)
        self.assertTrue(all(child.poll() is not None for child in self.children))

    def test_shared_input_output_limits_reject_oversized_frame_without_child(self):
        bank, commands = self.bank()
        with self.assertRaises(ValueError):
            bank.encode(np.zeros((1081, 1920, 3), np.uint8))
        self.assertEqual(commands.calls, 0)
        self.assertEqual(self.children, [])

    def test_frozen_command_uses_early_worker_dispatch(self):
        with patch.object(sys, "frozen", True, create=True):
            self.assertEqual(
                worker_command("frame", 12345, "token"),
                [sys.executable, "--jpeg-encode-worker", "frame", "12345", "token"],
            )

    def test_desktop_worker_dispatch_encodes_without_launching_application(self):
        def desktop_command(path, port, token):
            return [
                sys.executable,
                str(Path(__file__).resolve().parents[2] / "webview_ui.py"),
                "--jpeg-encode-worker",
                str(path),
                str(port),
                token,
            ]

        bank = ScreenshotEncoding(
            process_factory=self.start_process, command_factory=desktop_command
        )
        self.addCleanup(bank.close)
        with Image.open(BytesIO(bank.encode(self.rgb()))) as image:
            self.assertEqual(image.size, (48, 32))
        bank.close()
        self.assertTrue(all(child.poll() is not None for child in self.children))

    def test_worker_startup_connection_failure_releases_its_mapping(self):
        with patch.object(jpeg_worker.socket, "create_connection", side_effect=OSError):
            if sys.platform == "win32":
                name = f"Local\\mower-test-{secrets.token_hex(16)}"
                with self.assertRaises(OSError):
                    jpeg_worker.worker_main(name, 0, "a" * 64)
                self.assertFalse(windows_mapping_exists(name))
            else:
                with tempfile.TemporaryFile() as source:
                    source.truncate(MAPPING_BYTES)
                    descriptor = os.dup(source.fileno())
                    with self.assertRaises(OSError):
                        jpeg_worker.worker_main(str(descriptor), 0, "a" * 64)
                    with self.assertRaises(OSError):
                        os.fstat(descriptor)

    @unittest.skipIf(sys.platform == "win32", "POSIX descriptor passing")
    def test_unavailable_memfd_falls_back_to_unlinked_file(self):
        bank, _ = self.bank()
        with tempfile.TemporaryDirectory() as folder:
            with (
                patch.object(os, "memfd_create", side_effect=OSError, create=True),
                patch(
                    "arknights_mower.utils.screenshot_encoding.temporary_root",
                    return_value=Path(folder),
                ),
            ):
                self.assertEqual(bank.encode(self.rgb()), encode_jpeg(self.rgb()))
                self.assertEqual(list(Path(folder).iterdir()), [])

    def test_store_discards_failed_raw_frame_once_then_publishes_new_capture(self):
        bank, commands = self.bank(mode="exit", timeout=1)
        with tempfile.TemporaryDirectory() as folder:
            store = ScreenshotStore(Path(folder), lambda: 1, logger=Mock())
            self.addCleanup(store.close)
            store._encoding_workers = bank
            raw = []

            def inspect(frame):
                raw.append(weakref.ref(frame))
                return frame_shape(frame)

            with patch(
                "arknights_mower.utils.screenshot_encoding.frame_shape", new=inspect
            ):
                store.start()
                failed = store.submit_frame(self.rgb(), "run_order")
                wait_until(lambda: store.stats()["failed"] == 1)
                wait_until(lambda: store.stats()["pending_count"] == 0)
                gc.collect()
                self.assertTrue(all(reference() is None for reference in raw))
                self.assertEqual(store.stats()["encode_failed"], 1)
                self.assertEqual(commands.calls, 1)
                self.assertFalse((Path(folder) / failed).exists())
                newest = store.submit_frame(self.rgb())
                wait_until(
                    lambda: (
                        store.latest() is not None and store.latest().filename == newest
                    )
                )
                wait_until(lambda: store.stats()["pending_count"] == 0)
                self.assertEqual(
                    (Path(folder) / newest).read_bytes(), store.latest().data
                )
                self.assertEqual(commands.calls, 2)
                result = store.close(timeout=1)
                self.assertEqual(result["remaining_threads"], [])
                self.assertEqual(result["pending_bytes"], 0)
                self.assertEqual(result["raw_pending_bytes"], 0)
                self.assertTrue(
                    all(child.poll() is not None for child in self.children)
                )

    def test_store_flush_deadline_interrupts_hanging_child_and_releases_frame(self):
        bank, _ = self.bank(mode="hang", timeout=5)
        with tempfile.TemporaryDirectory() as folder:
            store = ScreenshotStore(Path(folder), lambda: 1, logger=Mock())
            self.addCleanup(store.close)
            store._encoding_workers = bank
            store.start()
            store.submit_frame(np.zeros((1080, 1920, 3), np.uint8), "run_order")
            wait_until(lambda: bank._slots[0]._channel is not None)
            self.assertEqual(store.stats()["raw_pending_bytes"], MAX_RAW_BYTES)
            started = time.monotonic()
            result = store.close(timeout=0.5)
            self.assertLess(time.monotonic() - started, 0.65)
            self.assertEqual(result["remaining_threads"], [])
            self.assertEqual(result["pending_count"], 0)
            self.assertEqual(result["raw_pending_bytes"], 0)
            self.assertTrue(all(child.poll() is not None for child in self.children))

    def test_hung_encoding_child_exits_and_removes_mapping_when_parent_dies(self):
        self.check_parent_death("parent")

    @unittest.skipUnless(sys.platform == "win32", "Windows kernel Job guarantee")
    def test_gil_held_native_encoding_and_startup_parent_death_reap_entire_job(self):
        for mode in ("parent_native", "parent_startup_native"):
            with self.subTest(mode=mode):
                self.check_parent_death(mode)

    def check_parent_death(self, mode):
        from arknights_mower.utils.update_runtime import process_alive

        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "owned.json"
            # The outer parent has no Job: only production JPEG ownership may reap.
            parent = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "arknights_mower.tests.jpeg_worker_fixtures",
                    mode,
                    str(report),
                    "0",
                    "unused",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            self.children.append(parent)
            try:
                wait_until(report.exists)
                owned = json.loads(report.read_text(encoding="utf-8"))
                self.assertTrue(process_alive(owned["pid"]))
                if sys.platform == "win32":
                    self.assertTrue(windows_mapping_exists(owned["mapping"]))
                parent.kill()
                parent.wait(timeout=1)
                wait_until(lambda: not process_alive(owned["pid"]))
                wait_until(lambda: not process_alive(owned["child_pid"]))
                if owned["descendant_pid"]:
                    wait_until(lambda: not process_alive(owned["descendant_pid"]))
                if sys.platform == "win32":
                    wait_until(lambda: not windows_mapping_exists(owned["mapping"]))
            finally:
                if parent.poll() is None:
                    parent.kill()
                    parent.wait(timeout=1)

    @unittest.skipUnless(sys.platform == "win32", "Windows kernel Job guarantee")
    def test_native_gil_hang_timeout_kills_launcher_and_descendants(self):
        from arknights_mower.utils.update_runtime import process_alive

        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "child.json"
            bank, _ = self.bank(mode="native_hang", timeout=2)
            with patch.dict(os.environ, MOWER_JPEG_FIXTURE_MARKER=str(marker)):
                with self.assertRaises(TimeoutError):
                    bank.encode(self.rgb())
            owned = json.loads(marker.read_text(encoding="utf-8"))
            wait_until(lambda: not process_alive(owned["pid"]))
            wait_until(lambda: not process_alive(owned["descendant_pid"]))
            self.assertTrue(all(child.poll() is not None for child in self.children))
            self.assertIsNone(bank._slots[0]._mapping)

    @unittest.skipUnless(sys.platform == "win32", "Windows kernel Job guarantee")
    def test_exited_launcher_reaps_gil_held_descendants_before_replacement(self):
        from arknights_mower.utils.update_runtime import process_alive

        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "child.json"
            bank, commands = self.bank(mode="wrapper_exit", timeout=3)
            with patch.dict(os.environ, MOWER_JPEG_FIXTURE_MARKER=str(marker)):
                with self.assertRaises(RuntimeError):
                    bank.encode(self.rgb())
            owned = json.loads(marker.read_text(encoding="utf-8"))
            self.assertFalse(process_alive(owned["pid"]))
            self.assertFalse(process_alive(owned["descendant_pid"]))
            self.assertTrue(bank.encode(self.rgb()).startswith(b"\xff\xd8"))
            self.assertEqual(commands.calls, 2)

    @unittest.skipUnless(sys.platform == "win32", "Windows kernel Job guarantee")
    def test_concurrent_stats_poll_cannot_close_a_handle_wait_is_using(self):
        child = self.start_process(
            [sys.executable, "-c", "import time; time.sleep(.15)"],
            cwd=Path(__file__).resolve().parents[2],
            env=os.environ.copy(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        kernel = child._kernel
        released = Event()
        stop = Event()
        failures = []

        class KernelWindow:
            def __getattr__(self, name):
                return getattr(kernel, name)

            def WaitForSingleObject(self, handle, milliseconds):
                if milliseconds:
                    # Expose the natural preemption before an unlocked handle wait.
                    if not released.wait(2):
                        raise TimeoutError("statistics poll did not release the window")
                return kernel.WaitForSingleObject(handle, milliseconds)

        child._kernel = KernelWindow()

        def statistics():
            try:
                while not stop.is_set():
                    if child.poll() is not None:
                        released.set()
                        return
                    stop.wait(0.001)
            except Exception as exc:
                failures.append(exc)
                released.set()

        observer = Thread(target=statistics)
        observer.start()
        try:
            self.assertEqual(child.wait(timeout=2), 0)
            self.assertEqual(failures, [])
        finally:
            stop.set()
            released.set()
            observer.join(1)
            child.kill()
            child.wait(timeout=1)
        self.assertFalse(observer.is_alive())

    def test_recognition_and_new_preview_continue_during_real_history_child_hang(self):
        from arknights_mower.utils import log
        from arknights_mower.utils.device.device import Device
        from arknights_mower.utils.recognize import Recognizer

        bank, _ = self.bank(mode="hang", timeout=5)
        rgb = np.full((1080, 1920, 3), (255, 0, 0), np.uint8)
        device = object.__new__(Device)
        device.check_current_focus = Mock(return_value=False)
        device.session_control = SimpleNamespace(
            capture=lambda: SimpleNamespace(unwrap=lambda: rgb)
        )
        with tempfile.TemporaryDirectory() as folder:
            store = ScreenshotStore(Path(folder), lambda: 1, logger=Mock())
            self.addCleanup(store.close)
            store._encoding_workers = bank
            store.start()
            store.submit_frame(rgb, "run_order")
            wait_until(lambda: bank._slots[0]._channel is not None)
            with patch.object(log, "_store", return_value=store):
                recog = Recognizer(device)
                self.assertIs(recog.img, rgb)
                self.assertEqual(int(recog.gray[0, 0]), 76)
                wait_until(lambda: store.latest() is not None)
                self.assertTrue(self.children[0].poll() is None)
            self.assertEqual(store.close(timeout=0.5)["remaining_threads"], [])
            self.assertTrue(all(child.poll() is not None for child in self.children))


if __name__ == "__main__":
    unittest.main()
