import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from mipc_local.app import Viewer, watch_status
from mipc_local.config import load_config, save_config
from mipc_local.play import MOTION_MARK, MotionAlert, MotionMeter

WIDTH = 64
HEIGHT = 36
DARK = bytes(WIDTH * HEIGHT * 3)
BRIGHT = bytes([255]) * (WIDTH * HEIGHT * 3)


class MotionAlertTests(unittest.TestCase):
    def test_mark_and_gap(self) -> None:
        alert = MotionAlert(gap=30)
        self.assertFalse(alert.check(MOTION_MARK - 1, 0))
        self.assertTrue(alert.check(MOTION_MARK, 1))
        self.assertFalse(alert.check(90, 20))
        self.assertTrue(alert.check(90, 31))

    def test_a_gap_starts_the_meter_afresh(self) -> None:
        meter = MotionMeter()
        meter.read(DARK, 0.0, WIDTH, HEIGHT)
        self.assertEqual(meter.read(BRIGHT, 3600.0, WIDTH, HEIGHT), 0)
        self.assertGreaterEqual(
            meter.read(DARK, 3600.6, WIDTH, HEIGHT), MOTION_MARK
        )

    def test_status_shows_the_last_motion(self) -> None:
        text = watch_status(14.0, 14.0, None, False, False, 40, "13:05:10")
        self.assertTrue(text.endswith(", last motion 13:05:10"))
        self.assertNotIn("last motion", watch_status(14.0, 14.0, None, False))

    def test_config_keeps_the_choice(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "config.json"
            save_config(path, "", "", alert=True)
            save_config(path, "", "")
            self.assertTrue(load_config(path)["motion_alert"])
            save_config(path, "", "", alert=False)
            self.assertNotIn("motion_alert", load_config(path))


class ViewerAlertTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.config = Path(self.folder.name) / "config.json"
        self.viewer = Viewer(self.root, config_file=self.config)

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def frames(self) -> None:
        self.viewer._show_rgb(DARK, WIDTH, HEIGHT)
        self.viewer._show_rgb(BRIGHT, WIDTH, HEIGHT)

    def test_resumed_picture_does_not_alert(self) -> None:
        self.viewer.motion_alert.set(True)
        clock = [100.0]
        with mock.patch("mipc_local.app.time.monotonic", lambda: clock[0]):
            with mock.patch.object(self.root, "bell") as bell:
                self.viewer._show_rgb(DARK, WIDTH, HEIGHT)
                self.viewer._stop_watch()
                clock[0] += 3600
                self.viewer._show_rgb(BRIGHT, WIDTH, HEIGHT)
        bell.assert_not_called()

    def test_ticking_again_rearms_the_alert(self) -> None:
        self.viewer.motion_alert.set(True)
        # The meter holds motion for a second (PEAK_S). On a busy machine
        # the two saves took longer than that and the test failed now and
        # then, so the clock is the test's: the untick and tick take 0.2 s.
        clock = [100.0]
        with mock.patch("mipc_local.app.time.monotonic", lambda: clock[0]):
            with mock.patch.object(self.root, "bell") as bell:
                self.frames()
                clock[0] += 0.1
                self.viewer.motion_alert.set(False)
                self.viewer._apply_alert()
                self.viewer.motion_alert.set(True)
                self.viewer._apply_alert()
                clock[0] += 0.1
                self.viewer._show_rgb(DARK, WIDTH, HEIGHT)
        self.assertEqual(bell.call_count, 2)

    def test_marker_survives_the_browser_title(self) -> None:
        self.viewer.motion_alert.set(True)
        with mock.patch.object(self.root, "bell"):
            self.frames()
        server = mock.Mock()
        with mock.patch(
            "mipc_local.web.start_browser",
            return_value=(server, ["http://127.0.0.1:8765/"]),
        ):
            self.viewer._start_browser()
        self.assertTrue(self.root.title().startswith("Motion "))
        self.assertTrue(self.root.title().endswith("http://127.0.0.1:8765/"))
        self.viewer._browser = None

    def test_painted_status_carries_the_time(self) -> None:
        self.viewer._last_motion = "13:05:10"
        gen = self.viewer._watch_gen
        self.viewer._latest = (DARK, WIDTH, HEIGHT, 14.0, 14.0)
        self.viewer._paint_latest(gen)
        self.assertIn("last motion 13:05:10", self.viewer.status.get())

    def test_off_stays_quiet(self) -> None:
        with mock.patch.object(self.root, "bell") as bell:
            self.frames()
        bell.assert_not_called()
        self.assertEqual(self.viewer._last_motion, "")

    def test_on_beeps_once_and_marks_the_title(self) -> None:
        self.viewer.motion_alert.set(True)
        self.viewer._apply_alert()
        self.assertTrue(json.loads(self.config.read_text())["motion_alert"])
        self.viewer._set_title("MIPC local  http://127.0.0.1:8765/")
        with mock.patch.object(self.root, "bell") as bell:
            self.frames()
            self.viewer._show_rgb(DARK, WIDTH, HEIGHT)
        bell.assert_called_once()
        title = self.root.title()
        self.assertTrue(title.startswith("Motion "))
        self.assertTrue(title.endswith("MIPC local  http://127.0.0.1:8765/"))
        self.viewer.motion_alert.set(False)
        self.viewer._apply_alert()
        self.assertEqual(self.root.title(), "MIPC local  http://127.0.0.1:8765/")
        self.assertEqual(self.viewer._last_motion, "")
        self.assertNotIn("motion_alert", json.loads(self.config.read_text()))


if __name__ == "__main__":
    unittest.main()
