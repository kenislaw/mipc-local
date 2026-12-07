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
        viewer._toggle_view()
        self.root.update()
        self.assertGreater(viewer.stage.winfo_height(), normal * 4)
        self.assertEqual(self.root.grid_slaves(row=0, column=0), [])
        self.assertEqual(self.root.grid_slaves(row=2, column=0), [])
        self.assertTrue(json.loads(self.config.read_text())["picture_only"])
        viewer._leave_views()
        self.root.update()
        self.assertEqual(viewer.stage.winfo_height(), normal)
        self.assertNotIn("picture_only", json.loads(self.config.read_text()))

    def test_opens_in_picture_only(self) -> None:
        save_config(self.config, "", "", only_picture=True)
        self.assertTrue(load_config(self.config)["picture_only"])
        save_config(self.config, "", "")
        self.assertTrue(load_config(self.config)["picture_only"])
        viewer = Viewer(self.root, config_file=self.config)
        self.assertTrue(viewer.picture_only.get())
        self.assertEqual(self.root.grid_slaves(row=0, column=0), [])

    def test_full_screen_is_not_stored_as_the_window_size(self) -> None:
        viewer = Viewer(self.root, config_file=self.config)
        self.root.withdraw()
        viewer._toggle_fullscreen()
        self.assertTrue(viewer._fullscreen)
        viewer._store_window()
        self.assertFalse(self.config.exists())
        viewer._leave_views()
        self.assertFalse(viewer._fullscreen)


if __name__ == "__main__":
    unittest.main()
