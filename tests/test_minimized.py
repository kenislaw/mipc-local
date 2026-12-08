"""A minimized window keeps serving its events while it waits (#183)."""

import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from mipc_local.app import Viewer


class MinimizedTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.viewer = Viewer(self.root, config_file=Path(self.folder.name) / "c.json")

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def pumped_during_a_call(self, state: str) -> int:
        calls = []
        with mock.patch.object(self.root, "state", return_value=state), \
                mock.patch.object(self.root, "winfo_viewable", return_value=0), \
                mock.patch.object(self.root, "update", side_effect=lambda: calls.append(1)):
            self.viewer._camera_call(lambda: time.sleep(0.2))
        return len(calls)

    def test_a_minimized_window_is_served_during_a_camera_call(self) -> None:
        # Minimized is not viewable, but a worker's Tk call still waits
        # for this thread: it must keep serving events.
        self.assertGreater(self.pumped_during_a_call("iconic"), 0)

    def test_a_withdrawn_window_is_left_alone(self) -> None:
        self.assertEqual(self.pumped_during_a_call("withdrawn"), 0)


    def test_a_minimized_window_is_served_while_the_stream_frees(self) -> None:
        calls = []
        with mock.patch.object(self.root, "state", return_value="iconic"),                 mock.patch.object(self.root, "winfo_viewable", return_value=0),                 mock.patch.object(self.root, "update", side_effect=lambda: calls.append(1)):
            self.viewer._pump(time.monotonic() + 0.15)
        self.assertGreater(len(calls), 0)

    def test_a_destroyed_window_ends_the_wait(self) -> None:
        with mock.patch.object(self.root, "state", side_effect=tk.TclError("gone")):
            started = time.monotonic()
            self.viewer._pump(started + 5)
        self.assertLess(time.monotonic() - started, 1)

if __name__ == "__main__":
    unittest.main()
