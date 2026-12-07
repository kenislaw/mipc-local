import io
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mipc_local.app import Viewer


def small_jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 36)).save(buffer, "JPEG")
    return buffer.getvalue()


class WindowCloseTests(unittest.TestCase):
    def test_closing_during_a_snapshot(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        jpeg = small_jpeg()

        class Slow:
            def snapshot(self) -> bytes:
                time.sleep(0.3)
                return jpeg

        with tempfile.TemporaryDirectory() as folder:
            viewer = Viewer(root, config_file=Path(folder) / "config.json")
            viewer.session = Slow()
            root.update()
            # The close arrives while the request runs, as a click on
            # the window's X button would.
            root.after(50, viewer._close)
            viewer.snapshot()
        self.assertEqual(viewer.status.get(), "The window closed")


    def test_closing_during_connect_starts_nothing(self) -> None:
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        done: list[str] = []

        class Slow:
            def __init__(self, *_args: object) -> None:
                pass

            def connect(self) -> str:
                return ""

            def read_hardware(self) -> object:
                time.sleep(0.3)
                raise RuntimeError("not reached in time")

            def read_patrol(self) -> bool:
                done.append("read_patrol")
                return False

            def stream_url(self) -> str:
                return ""

        with tempfile.TemporaryDirectory() as folder:
            viewer = Viewer(
                root,
                session_factory=Slow,
                config_file=Path(folder) / "config.json",
            )
            for name in ("_start_watch", "_sync_copy", "_start_ping"):
                setattr(viewer, name, lambda name=name: done.append(name))
            root.update()
            root.after(100, viewer._close)
            viewer.connect()
        self.assertEqual(done, [])


class StaleReadTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.viewer = Viewer(
            self.root, config_file=Path(self.folder.name) / "config.json"
        )

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def test_a_change_during_the_read_reads_again(self) -> None:
        old = mock.Mock(name="old")
        new = mock.Mock(name="new")
        for state in (old, new):
            state.disk.present = False
        answers = [old, new]
        reads: list[object] = []

        class Session:
            def read_hardware(self) -> object:
                reads.append(answers[len(reads)])
                return reads[-1]

        self.viewer.session = Session()

        def call(fn):
            value = fn()
            if len(reads) == 1:
                # A slider moved during the first read; its change went
                # to the camera after that read.
                self.viewer._hardware_sent += 1
            return value

        shown: list[object] = []
        self.viewer._camera_call = call
        self.viewer._show_hardware = shown.append
        self.viewer._restore_sliders = lambda _state: ""
        self.viewer._load_hardware()
        self.assertEqual(len(reads), 2)
        self.assertEqual(shown, [new])

    def test_run_hardware_counts_each_change(self) -> None:
        self.viewer.session = object()
        self.viewer._camera_call = lambda fn: fn()
        before = self.viewer._hardware_sent
        self.viewer._run_hardware(lambda: None, "Saved")
        self.assertEqual(self.viewer._hardware_sent, before + 1)
        self.assertEqual(self.viewer.status.get(), "Saved")


if __name__ == "__main__":
    unittest.main()
