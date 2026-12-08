import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from mipc_local.review import RESCAN_S, Clip, FootageWindow


class FootageFeedbackTests(unittest.TestCase):
    """#157: what the Footage window says."""

    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.base = Path(self.folder.name)

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def test_a_missing_folder_says_so(self) -> None:
        window = FootageWindow(self.root, session=None, folder=self.base / "gone")
        self.assertEqual(window.status.get(), f"Folder not found: {self.base / 'gone'}")

    def test_focus_finds_new_footage_and_playing_keeps_its_line(self) -> None:
        window = FootageWindow(self.root, session=None, folder=self.base)
        self.assertTrue(window.status.get().startswith("No saved footage in "))
        (self.base / "20261206-100000.mp4").write_bytes(b"x" * 4096)
        event = mock.Mock(widget=window.window)
        # Too soon after the last read: nothing.
        window._focus_scan(event)
        self.assertFalse(window._clips)
        window._scanned_at = time.monotonic() - RESCAN_S - 1
        window._focus_scan(event)
        self.assertEqual(len(window._clips), 1)
        self.assertEqual(window.status.get(), "Grey has no recording.")
        window._alive = True
        window.status.set("Playing the copy on this PC.")
        window.refresh()
        self.assertEqual(window.status.get(), "Playing the copy on this PC.")
        window._alive = False

    def test_an_unreadable_copy_says_which(self) -> None:
        clip_path = self.base / "20261206-100000.mp4"
        clip_path.write_bytes(b"x" * 4096)
        window = FootageWindow(self.root, session=None, folder=self.base)
        window._ffmpeg_lookup = lambda: "ffmpeg"
        window.motion.set("Sampled motion 40%")
        clip = window._clips[0]
        with mock.patch("mipc_local.review.file_command", side_effect=OSError("io")):
            window._play(clip, 0)
        self.assertEqual(window.status.get(), f"Cannot read {clip_path.name}")
        self.assertEqual(window.motion.get(), "Sampled still")
        self.assertEqual(window.transport.get(), "Start")


if __name__ == "__main__":
    unittest.main()
