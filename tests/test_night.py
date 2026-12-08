import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from mipc_local.app import Viewer, picture_brightness
from mipc_local.config import load_config, night_by_pc, night_levels, save_config
from mipc_local.night import (
    DARK_S,
    NIGHT_OFF,
    NIGHT_ON,
    PROBE_LOOK_S,
    PROBE_S,
    NightKeeper,
)


class KeeperTests(unittest.TestCase):
    def test_a_light_room_stays_in_colour(self) -> None:
        keeper = NightKeeper()
        self.assertEqual(keeper.start(0.0), "day")
        for t in range(0, 600, 2):
            self.assertIsNone(keeper.update(float(t), 115))
        self.assertEqual(keeper.mode, "day")

    def test_dark_for_a_while_turns_night_vision_on(self) -> None:
        keeper = NightKeeper()
        keeper.start(0.0)
        self.assertIsNone(keeper.update(PROBE_LOOK_S, 120))
        # A short dip (a hand over the lens) does not switch.
        self.assertIsNone(keeper.update(10.0, 20))
        self.assertIsNone(keeper.update(12.0, 120))
        self.assertIsNone(keeper.update(20.0, NIGHT_ON - 1))
        self.assertEqual(keeper.update(20.0 + DARK_S, NIGHT_ON - 1), "night")
        self.assertIn("dark", keeper.reason)

    def test_night_vision_looks_at_the_room_now_and_then(self) -> None:
        keeper = NightKeeper()
        keeper.start(0.0)
        self.assertEqual(keeper.update(PROBE_LOOK_S, 10), "night")
        on = PROBE_LOOK_S
        # In night vision the infrared lights the picture: no decision.
        self.assertIsNone(keeper.update(on + 100, 200))
        self.assertEqual(keeper.update(on + PROBE_S, 80), "day")
        look = on + PROBE_S
        # Still dark when it looks: back to night vision.
        self.assertIsNone(keeper.update(look + 1, 10))
        self.assertEqual(keeper.update(look + PROBE_LOOK_S, 10), "night")
        # Light when it looks: stays in colour.
        self.assertEqual(keeper.update(look + PROBE_LOOK_S + PROBE_S, 10), "day")
        self.assertIsNone(
            keeper.update(look + 2 * PROBE_LOOK_S + PROBE_S, NIGHT_OFF)
        )
        self.assertEqual(keeper.mode, "day")
        self.assertIn("light", keeper.reason)

    def test_levels_from_a_dark_room_and_a_keeper_that_uses_them(self) -> None:
        from mipc_local.night import LEVEL_GAP, levels_from_dark

        self.assertEqual(levels_from_dark(80.4), (85, 85 + LEVEL_GAP))
        self.assertEqual(levels_from_dark(0), (5, 5 + LEVEL_GAP))
        keeper = NightKeeper(85, 100)
        keeper.start(0.0)
        # 80 is dark for this room, though over the default level.
        self.assertEqual(keeper.update(PROBE_LOOK_S, 80), "night")

    def test_brightness_of_a_frame(self) -> None:
        self.assertAlmostEqual(picture_brightness(bytes([200]) * (64 * 36 * 3), 64, 36), 200, delta=1)
        self.assertIsNone(picture_brightness(b"short", 64, 36))

    def test_the_look_is_timed_from_when_the_camera_took_it(self) -> None:
        keeper = NightKeeper()
        keeper.start(0.0)
        # The send took 8 s: a frame 4 s after the decision is too soon.
        keeper.sent(8.0)
        self.assertIsNone(keeper.update(PROBE_LOOK_S, 10))
        self.assertEqual(keeper.update(8.0 + PROBE_LOOK_S, 10), "night")
        keeper.sent(20.0)
        self.assertIsNone(keeper.update(8.0 + PROBE_S, 10))
        self.assertEqual(keeper.update(20.0 + PROBE_S, 10), "day")


class ViewerNightTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.file = Path(self.folder.name) / "config.json"
        self.viewer = Viewer(self.root, config_file=self.file)
        self.sent: list[str] = []

        class Session:
            def set_image(inner, setup) -> None:
                self.sent.append(setup.mode)

        self.viewer.session = Session()

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def test_pc_choice_is_kept_and_sends_day_or_night(self) -> None:
        clock = [1000.0]

        def now() -> float:
            clock[0] += 3.0
            return clock[0]

        dark = bytes([10]) * (32 * 18 * 3)
        with mock.patch("mipc_local.app.time.monotonic", now):
            self.viewer.night.set("pc")
            self.viewer._apply_night()
            self.assertEqual(self.sent, ["day"])
            self.assertTrue(night_by_pc(load_config(self.file)))
            for _ in range(20):
                self.viewer._night_tick(dark, 32, 18)
                self.root.update()
        self.assertEqual(self.sent[-1], "night")
        self.assertIn("Night vision on (PC:", self.viewer.status.get())
        self.viewer.night.set("auto")
        self.viewer._apply_night()
        self.assertFalse(night_by_pc(load_config(self.file)))

    def test_a_send_that_fails_or_waits_for_connect_is_tried_again(self) -> None:
        clock = [1000.0]

        def now() -> float:
            clock[0] += 3.0
            return clock[0]

        light = bytes([200]) * (32 * 18 * 3)
        session = self.viewer.session
        self.viewer.session = None
        self.viewer.night.set("pc")
        self.viewer._apply_night()
        self.assertIn("after Connect", self.viewer.status.get())
        self.assertIsNone(self.viewer._night_keeper.mode)
        self.viewer.session = session
        with mock.patch("mipc_local.app.time.monotonic", now):
            # The first frame after Connect turns the camera to colour.
            self.viewer._night_tick(light, 32, 18)
            self.root.update()
        self.assertEqual(self.sent, ["day"])

        class Refusing:
            def set_image(inner, setup) -> None:
                raise OSError("refused")

        self.viewer.session = Refusing()
        with mock.patch("mipc_local.app.time.monotonic", now):
            self.viewer._night_tick(light, 32, 18)
            self.root.update()
        # A new session starts over; its send failed, so it is tried again.
        self.assertIsNone(self.viewer._night_keeper.mode)
        self.assertFalse(self.viewer._night_busy)

    def test_no_decision_during_a_move_or_inside_a_frame(self) -> None:
        dark = bytes([10]) * (32 * 18 * 3)
        self.viewer.night.set("pc")
        self.viewer._route = {"going": 1}
        self.viewer._night_tick(dark, 32, 18)
        self.root.update()
        self.assertEqual(self.sent, [])
        self.viewer._route = None
        self.viewer._night_tick(dark, 32, 18)
        # The send waits for the event loop, not the frame.
        self.assertEqual(self.sent, [])
        self.assertTrue(self.viewer._night_busy)
        self.root.update()
        self.assertEqual(self.sent, ["day"])
        self.assertGreater(self.viewer._night_quiet_until, 0.0)

    def test_the_motion_alert_is_quiet_after_a_switch(self) -> None:
        frame = bytes([10]) * (32 * 18 * 3)
        self.viewer.motion_alert.set(True)
        self.viewer._present = lambda image: None
        self.viewer._night_quiet_until = float("inf")
        with mock.patch.object(self.viewer._alert, "check", return_value=True) as check, \
                mock.patch.object(self.viewer, "_on_motion") as alert:
            self.viewer._show_rgb(frame, 32, 18)
            check.assert_not_called()
            self.viewer._night_quiet_until = 0.0
            self.viewer._show_rgb(frame, 32, 18)
        alert.assert_called_once()

    def test_set_dark_level_measures_in_colour_and_keeps_the_levels(self) -> None:
        grey = bytes([70]) * (32 * 18 * 3)
        self.viewer.watch.set(True)
        self.viewer._last_frame = (grey, 32, 18)
        self.viewer._frame_at = 10**9
        with mock.patch("mipc_local.app.time.monotonic", return_value=10**9):
            self.viewer._calibrate_night()
        self.assertEqual(self.sent, ["day"])
        self.assertTrue(self.viewer._night_busy)
        session = self.viewer.session
        samples: list[float] = []
        for _ in range(3):
            with mock.patch.object(self.viewer.root, "after"):
                self.viewer._dark_sample(session, samples)
        self.assertFalse(self.viewer._night_busy)
        self.assertEqual(night_levels(load_config(self.file)), (75, 90))
        self.assertEqual((self.viewer._night_keeper.on, self.viewer._night_keeper.off), (75, 90))
        self.assertIn("goes on under brightness 75", self.viewer.status.get())
        self.assertIn("Choose PC", self.viewer.status.get())
        # Not PC: the owner's mode went back to the camera.
        self.assertEqual(self.sent[-1], "auto")
        root = tk.Tk()
        root.withdraw()
        try:
            again = Viewer(root, config_file=self.file)
            self.assertEqual(again._night_keeper.on, 75)
        finally:
            root.destroy()

    def test_set_dark_level_needs_a_picture(self) -> None:
        self.viewer.watch.set(False)
        self.viewer._calibrate_night()
        self.assertIn("Turn on Watch first", self.viewer.status.get())
        self.assertEqual(self.sent, [])

    def test_the_choice_loads(self) -> None:
        save_config(self.file, "", "", night_pc=True)
        root = tk.Tk()
        root.withdraw()
        try:
            self.assertEqual(Viewer(root, config_file=self.file).night.get(), "pc")
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
