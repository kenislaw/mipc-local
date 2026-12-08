import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path

from mipc_local.app import Viewer
from mipc_local.config import load_config, save_config

# The picture height at the default 1000x700 window before Picture only.
# A new control must not take height from the picture.
DEFAULT_STAGE_H = 115


class PictureOnlyTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.folder = tempfile.TemporaryDirectory()
        self.config = Path(self.folder.name) / "config.json"

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def test_picture_keeps_its_height(self) -> None:
        viewer = Viewer(self.root, config_file=self.config)
        self.root.update()
        self.assertGreaterEqual(viewer.stage.winfo_height(), DEFAULT_STAGE_H)

    def test_toggle_hides_panels_and_is_kept(self) -> None:
        viewer = Viewer(self.root, config_file=self.config)
        self.root.update()
        normal = viewer.stage.winfo_height()
        # The picture takes most of the room the panels leave (#169: a
        # shorter Hardware panel makes the normal picture taller, so a
        # fixed ratio no longer fits).
        panels = sum(panel.winfo_height() for panel in viewer._panels)
        viewer._toggle_view()
        self.root.update()
        self.assertGreater(viewer.stage.winfo_height(), normal + panels // 2)
        self.assertEqual(self.root.grid_slaves(row=0, column=0), [])
        self.assertEqual(self.root.grid_slaves(row=2, column=0), [])
        self.assertTrue(json.loads(self.config.read_text())["picture_only"])
        viewer._leave_views()
        self.root.update()
        self.assertEqual(viewer.stage.winfo_height(), normal)
        rows = [int(panel.grid_info()["row"]) for panel in viewer._panels]
        self.assertEqual(rows, [0, 2])
        self.assertNotIn("picture_only", json.loads(self.config.read_text()))

    def test_opens_in_picture_only(self) -> None:
        save_config(self.config, "", "", only_picture=True)
        self.assertTrue(load_config(self.config)["picture_only"])
        save_config(self.config, "", "")
        self.assertTrue(load_config(self.config)["picture_only"])
        viewer = Viewer(self.root, config_file=self.config)
        self.assertTrue(viewer.picture_only.get())
        self.assertEqual(self.root.grid_slaves(row=0, column=0), [])

    def test_hidden_fields_lose_the_keys(self) -> None:
        viewer = Viewer(self.root, config_file=self.config)
        self.root.update()
        address = self.root.nametowidget(".!frame.!labelframe.!entry")
        # focus_set, not focus_force: a test must not take the focus
        # from the app the owner is using.
        address.focus_set()
        self.root.update()
        viewer._toggle_view()
        self.root.update()
        self.assertIs(self.root.focus_lastfor(), viewer.stage)

    def test_full_screen_is_not_stored_as_the_window_size(self) -> None:
        viewer = Viewer(self.root, config_file=self.config)
        self.root.update()
        # On a busy machine the window's own 800 ms size timer can fire
        # inside update() and store the size first: this test is about
        # the full-screen flag, so drop that timer.
        if viewer._window_job is not None:
            self.root.after_cancel(viewer._window_job)
            viewer._window_job = None
        self.config.unlink(missing_ok=True)
        # The flag alone, so the test does not take over the screen.
        viewer._fullscreen = True
        viewer._store_window()
        self.assertFalse(self.config.exists())
        viewer._fullscreen = False
        viewer._store_window()
        self.assertTrue(self.config.exists())


if __name__ == "__main__":
    unittest.main()
