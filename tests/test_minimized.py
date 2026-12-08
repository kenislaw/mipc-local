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

    def test_a_move_started_minimized_gets_its_stop_window_on_restore(self) -> None:
        from types import SimpleNamespace

        from mipc_local.app import BusyNotice, _QuietNotice

        viewer = self.viewer
        # Minimized: the move's notice is quiet, but keeps its words.
        viewer._route = {"going": "Going to position 1"}
        viewer._route_busy = viewer._open_notice("Camera", "Going to position 1", viewer.stop_route)
        self.assertIsInstance(viewer._route_busy, _QuietNotice)
        viewer._route_busy.set_text("Going to position 1: turning")
        with mock.patch.object(self.root, "winfo_viewable", return_value=1):
            viewer._on_map(SimpleNamespace(widget=self.root))
        busy = viewer._route_busy
        self.assertIsInstance(busy, BusyNotice)
        self.assertEqual(busy.message.get(), "Going to position 1: turning")
        busy.close()
        # No move under way, or a child's map: nothing opens.
        viewer._route = None
        viewer._route_busy = None
        viewer._on_map(SimpleNamespace(widget=self.root))
        self.assertIsNone(viewer._route_busy)

    def test_a_real_restore_opens_one_stop_window(self) -> None:
        from mipc_local.app import BusyNotice

        viewer = self.viewer
        errors: list[object] = []
        self.root.report_callback_exception = lambda *args: errors.append(args)
        self.root.iconify()
        self.root.update()
        viewer._route = {"going": "Going to position 2"}
        viewer._route_busy = viewer._open_notice("Camera", "Going to position 2", viewer.stop_route)
        self.root.deiconify()
        self.root.update()
        busy = viewer._route_busy
        self.assertIsInstance(busy, BusyNotice)
        self.assertEqual(busy.window.title(), "Camera")
        labels = [
            child.cget("text")
            for child in busy.window.winfo_children()
            if child.winfo_class() == "TButton"
        ]
        self.assertIn("Stop", labels)
        # Shown again (minimize, restore): the same window, not a second.
        self.root.iconify()
        self.root.update()
        self.root.deiconify()
        self.root.update()
        self.assertIs(viewer._route_busy, busy)
        self.assertEqual(errors, [])
        busy.close()
        viewer._route = None
        viewer._route_busy = None
        self.root.withdraw()

if __name__ == "__main__":
    unittest.main()
