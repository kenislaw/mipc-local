import tempfile
import time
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


def readings(keeper, start: float, end: float, value: float):
    """Feed one reading every 2 s, as the window checks, up to end;
    return the last answer."""
    answer = None
    at = start
    while at <= end + 1e-9:
        answer = keeper.update(at, value)
        if answer:
            return answer
        at += 2.0
    return answer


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
        self.assertIsNone(readings(keeper, 20.0, 20.0 + DARK_S - 2, NIGHT_ON - 1))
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
        # Timed from the send (20), not from the decision (12).
        self.assertIsNone(keeper.update(12.0 + PROBE_S, 10))
        self.assertEqual(keeper.update(20.0 + PROBE_S, 10), "day")

    # The owner's camera, 00:57 (#195): brightness every 0.33 s from the
    # switch to colour in a dark room, and from the switch to night vision.
    TO_COLOUR = [5.9, 1.8, 3.9, 5.2, 5.8, 6.3, 6.6, 6.6, 6.7, 6.6, 6.6, 6.6]
    TO_NIGHT = [13.8, 13.8, 13.8, 13.8, 79.6, 100.0, 33.4, 36.0, 37.0, 37.2,
                31.9, 31.4, 31.3, 31.0, 31.0, 31.0, 31.0, 31.0]

    def test_the_look_ends_once_the_colour_picture_settles(self) -> None:
        from mipc_local.night import LOOK_MIN_S

        keeper = NightKeeper()
        # Night vision showed brightness 30.7 before the look.
        keeper.start(0.0, 30.7)
        decided = None
        for n, value in enumerate(self.TO_COLOUR):
            decided = keeper.update(n / 3, value)
            if decided:
                break
        self.assertEqual(decided, "night")
        self.assertGreaterEqual(n / 3, LOOK_MIN_S)
        self.assertLess(n / 3, PROBE_LOOK_S)

    def test_a_look_still_settling_waits(self) -> None:
        keeper = NightKeeper()
        keeper.start(0.0)
        # Exposure still climbing: no early decision.
        for n in range(int(PROBE_LOOK_S * 4)):
            self.assertIsNone(keeper.update(n / 4, 10 + 3 * n))
        # At the limit it decides on what it sees, as before.
        self.assertIsNone(keeper.update(PROBE_LOOK_S, NIGHT_OFF + 10))
        self.assertEqual(keeper.mode, "day")

    def test_a_light_turned_off_switches_within_seconds(self) -> None:
        from mipc_local.night import DARK_FAST_S

        keeper = NightKeeper()
        keeper.start(0.0)
        self.assertIsNone(keeper.update(PROBE_LOOK_S, 120))
        self.assertIsNone(readings(keeper, 6.0, 8.0, 120))
        self.assertIsNone(readings(keeper, 10.0, 10.0 + DARK_FAST_S - 2, 8))
        self.assertEqual(keeper.update(10.0 + DARK_FAST_S, 8), "night")
        # Fast, so maybe a hand at the lens: it looks again in a minute.
        from mipc_local.night import PROBE_FAST_S

        fast = 10.0 + DARK_FAST_S
        self.assertIsNone(keeper.update(fast + PROBE_FAST_S - 1, 120))
        self.assertEqual(keeper.update(fast + PROBE_FAST_S, 120), "day")
        # Dim, not dark: the half minute still holds.
        keeper.start(100.0)
        self.assertIsNone(readings(keeper, 100.0 + PROBE_LOOK_S, 108.0, 120))
        self.assertIsNone(readings(keeper, 110.0, 110.0 + DARK_S - 2, NIGHT_ON - 5))
        self.assertEqual(keeper.update(110.0 + DARK_S, NIGHT_ON - 5), "night")

    def test_a_lost_send_ends_the_look(self) -> None:
        keeper = NightKeeper()
        keeper.start(0.0)
        keeper.lost()
        # Not looking: the window goes back to its every-2 s retry pace.
        self.assertIsNone(keeper.look_since)

    def test_the_ten_minute_look_starts_from_the_night_picture(self) -> None:
        keeper = NightKeeper()
        keeper.start(0.0, 31.0)
        self.assertEqual(readings(keeper, PROBE_LOOK_S, PROBE_LOOK_S, 6), "night")
        night = PROBE_LOOK_S
        self.assertIsNone(keeper.update(night + PROBE_S - 1, 31.0))
        self.assertEqual(keeper.update(night + PROBE_S, 31.0), "day")
        # Dark and steady from the first colour frame: the change from
        # the night picture (31) is there, so the look ends early.
        look = night + PROBE_S
        answer = None
        for n in range(1, 16):
            answer = keeper.update(look + n / 4, 6.0)
            if answer:
                break
        self.assertEqual(answer, "night")
        self.assertLess(n / 4, PROBE_LOOK_S)

    def test_the_ten_minute_look_ignores_the_view_before_a_go(self) -> None:
        keeper = NightKeeper(on=12, off=27)
        keeper.start(0.0, 31.0)
        self.assertEqual(readings(keeper, PROBE_LOOK_S, PROBE_LOOK_S, 6), "night")
        night = PROBE_LOOK_S
        # A Go turned to a brighter view; the check comes at the new one.
        self.assertIsNone(keeper.update(night + PROBE_S - 2, 60.0))
        self.assertEqual(keeper.update(night + PROBE_S, 31.0), "day")
        look = night + PROBE_S
        # The picture lags 2 s: still the night picture of the new view.
        for n in range(1, 9):
            self.assertIsNone(keeper.update(look + n / 4, 31.0))
        answer = None
        for n in range(9, 17):
            answer = keeper.update(look + n / 4, 6.0)
            if answer:
                break
        self.assertEqual(answer, "night")

    def test_dark_timers_restart_after_checks_were_skipped(self) -> None:
        from mipc_local.night import DARK_FAST_S, GAP_S

        keeper = NightKeeper()
        keeper.start(0.0)
        self.assertIsNone(readings(keeper, PROBE_LOOK_S, 8.0, 120))
        self.assertIsNone(keeper.update(10.0, 8))
        # A move skipped the checks: one dark reading after it is not
        # DARK_FAST_S of dark.
        after = 10.0 + GAP_S + DARK_FAST_S
        self.assertIsNone(keeper.update(after, 8))
        self.assertIsNone(readings(keeper, after + 2, after + DARK_FAST_S - 2, 8))
        self.assertEqual(keeper.update(after + DARK_FAST_S, 8), "night")

    def test_a_switch_settles_after_it_changed_the_picture(self) -> None:
        from mipc_local.night import SwitchSettle

        settle = SwitchSettle(0.0)
        done = [settle.feed(n / 3, v) for n, v in enumerate(self.TO_NIGHT)]
        first = done.index(True)
        # Steady before the flash is the camera not switched yet.
        self.assertGreater(first, 4)
        # 31.9 to 31.0 over a second: settled about 1.3 s after it.
        self.assertEqual(first, 13)
        self.assertFalse(SwitchSettle(0.0).feed(0.5, 13.8))
        # A switch that never shows is taken as done after SWITCH_NONE_S.
        from mipc_local.night import SWITCH_NONE_S

        unchanged = SwitchSettle(0.0)
        done = [unchanged.feed(n / 3, 13.8) for n in range(30)]
        self.assertAlmostEqual(done.index(True) / 3, SWITCH_NONE_S, delta=0.34)
        # Seeded with the picture before the switch, the first reading
        # after it already counts as the change.
        seeded = SwitchSettle(0.0, 31.0)
        done = [seeded.feed(n / 3, v) for n, v in enumerate(KeeperTests.TO_COLOUR)]
        self.assertTrue(seeded.changed)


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
        # A new session starts over; its send failed, so it is tried again,
        # but not before NIGHT_RETRY_S.
        self.assertIsNone(self.viewer._night_keeper.mode)
        self.assertFalse(self.viewer._night_busy)
        self.assertGreater(self.viewer._night_checked, clock[0] + 20)

    def test_no_decision_during_a_move_or_inside_a_frame(self) -> None:
        dark = bytes([10]) * (32 * 18 * 3)
        self.viewer.night.set("pc")
        # A send still waiting: no tick decides anything.
        self.viewer._night_busy = True
        self.viewer._night_tick(dark, 32, 18)
        self.assertIsNone(self.viewer._night_keeper.mode)
        self.viewer._night_busy = False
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

    def _frames(self, values, start: float, every: float = 1 / 3) -> float:
        """Show frames of these brightnesses; return the last frame's time."""
        self.viewer._present = lambda image: None
        at = start
        for n, value in enumerate(values):
            at = start + n * every
            with mock.patch("mipc_local.app.time.monotonic", return_value=at):
                self.viewer._show_rgb(bytes([round(value)]) * (32 * 18 * 3), 32, 18)
        return at

    def test_motion_is_judged_again_once_the_switch_settled(self) -> None:
        from mipc_local.app import NIGHT_QUIET_S

        self.viewer._switch_quiet(1000.0)
        self.assertEqual(self.viewer._night_quiet_until, 1000.0 + NIGHT_QUIET_S)
        self._frames(KeeperTests.TO_NIGHT, 1000.0)
        # Settled at frame 13 (1004.3 s), not at 1008.
        self.assertAlmostEqual(self.viewer._night_quiet_until, 1000.0 + 13 / 3, places=3)
        self.assertIsNone(self.viewer._switch_settle)

    def test_a_switch_that_never_shows_ends_the_quiet_sooner(self) -> None:
        from mipc_local.app import NIGHT_QUIET_S
        from mipc_local.night import SWITCH_NONE_S

        self.viewer._switch_quiet(1000.0)
        self._frames([40.0] * 10, 1000.0, every=0.25)
        self.assertEqual(self.viewer._night_quiet_until, 1000.0 + NIGHT_QUIET_S)
        self._frames([40.0] * 10, 1002.5, every=0.25)
        self.assertEqual(self.viewer._night_quiet_until, 1000.0 + SWITCH_NONE_S)
        self.assertIsNone(self.viewer._switch_settle)

    def test_the_watch_ends_at_the_limit(self) -> None:
        from mipc_local.app import NIGHT_QUIET_S

        self.viewer._switch_quiet(1000.0)
        self._frames([40.0], 1000.0 + NIGHT_QUIET_S + 1)
        self.assertIsNone(self.viewer._switch_settle)

    def test_the_motion_meter_starts_afresh_when_the_quiet_ends(self) -> None:
        self.viewer._switch_quiet(1000.0)
        with mock.patch.object(self.viewer._motion, "reset") as reset:
            self._frames(KeeperTests.TO_NIGHT, 1000.0)
        reset.assert_called_once()

    def test_a_lagging_picture_does_not_end_the_look(self) -> None:
        # The camera switched to colour, but for 2 s the picture is still
        # the night vision one (#196 review): no verdict from it.
        keeper = NightKeeper(on=12, off=27)
        keeper.start(0.0, 31.0)
        for n in range(8):
            self.assertIsNone(keeper.update(n / 4, 31.0))
        for n in range(8, 15):
            answer = keeper.update(n / 4, 6.0)
            if answer:
                break
        self.assertEqual(answer, "night")

    def test_a_switch_by_hand_quiets_the_motion_alert(self) -> None:
        with mock.patch("mipc_local.app.time.monotonic", return_value=500.0):
            self.viewer.night.set("night")
            self.viewer._apply_night()
        self.assertEqual(self.sent, ["night"])
        self.assertGreater(self.viewer._night_quiet_until, 500.0)
        self.assertIsNotNone(self.viewer._switch_settle)

    def test_a_refused_switch_by_hand_quiets_nothing(self) -> None:
        class Refusing:
            def set_image(inner, setup) -> None:
                raise OSError("refused")

        self.viewer.session = Refusing()
        self.viewer.night.set("day")
        self.viewer._apply_night()
        self.assertEqual(self.viewer._night_quiet_until, 0.0)
        self.root.update()

    def test_the_look_is_checked_often_enough_to_end_early(self) -> None:
        self.viewer.night.set("pc")
        # Night vision before the look, brightness 31.
        self.viewer._last_frame = (bytes([31]) * (32 * 18 * 3), 32, 18)
        self.viewer._frame_at = 2000.0
        with mock.patch("mipc_local.app.time.monotonic", return_value=2000.0):
            self.viewer._apply_night()
        self.assertEqual(self.sent, ["day"])
        dark = bytes([6]) * (32 * 18 * 3)
        at = 2000.0
        while self.sent[-1] != "night" and at < 2010.0:
            at += 0.3
            with mock.patch("mipc_local.app.time.monotonic", return_value=at):
                self.viewer._night_tick(dark, 32, 18)
                self.root.update()
        self.assertEqual(self.sent[-1], "night")
        # Settled from the start, so 1.5 s; every 2 s would make it 4 or more.
        self.assertLess(at - 2000.0, 2.5)

    def calibrate(self, value: int = 70) -> dict:
        self.viewer.watch.set(True)
        self.viewer._last_frame = (bytes([value]) * (32 * 18 * 3), 32, 18)
        self.viewer._frame_at = time.monotonic()
        scheduled: list = []
        with mock.patch.object(self.viewer.root, "after", lambda ms, fn: scheduled.append(fn)):
            self.viewer._calibrate_night()
        self.scheduled = scheduled
        return scheduled

    def step(self, fresh: bool = True) -> None:
        """Run the next scheduled sample, with a new frame or not."""
        if fresh:
            time.sleep(0.001)
            self.viewer._frame_at = time.monotonic()
        fn = self.scheduled.pop()
        with mock.patch.object(self.viewer.root, "after", lambda ms, f: self.scheduled.append(f)):
            fn()

    def test_set_dark_level_measures_in_colour_and_keeps_the_levels(self) -> None:
        self.calibrate()
        self.assertEqual(self.sent, ["day"])
        # Any picture change while measuring keeps colour.
        self.viewer.night.set("night")
        self.viewer._apply_image("Picture saved")
        self.assertEqual(self.sent[-1], "day")
        self.viewer.night.set("auto")
        for _ in range(3):
            self.step()
        self.assertIsNone(self.viewer._calibrating)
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

    def test_set_dark_level_quiets_the_motion_alert(self) -> None:
        self.calibrate()
        self.assertGreater(self.viewer._night_quiet_until, 0.0)
        self.assertIsNotNone(self.viewer._switch_settle)

    def test_giving_the_mode_back_quiets_the_motion_alert(self) -> None:
        self.viewer.night.set("night")
        self.viewer._end_calibration("Dark level set")
        self.assertEqual(self.sent, ["night"])
        self.assertIsNotNone(self.viewer._switch_settle)

    def test_the_quiet_starts_from_the_picture_before_the_switch(self) -> None:
        # The new picture shows from the first frame: against the one
        # before the switch, that is the change, so the quiet ends early.
        self.viewer._last_frame = (bytes([31]) * (32 * 18 * 3), 32, 18)
        self.viewer._frame_at = 1000.0
        with mock.patch("mipc_local.app.time.monotonic", return_value=1000.0):
            self.viewer._switch_quiet(1000.0)
        self._frames([6.0] * 12, 1000.1, every=0.25)
        self.assertLess(self.viewer._night_quiet_until, 1003.0)

    def test_a_stale_picture_is_not_measured(self) -> None:
        self.calibrate()
        for _ in range(7):
            if not self.scheduled:
                break
            self.step(fresh=False)
        self.assertIsNone(self.viewer._calibrating)
        self.assertIn("no picture from the camera", self.viewer.status.get())
        self.assertIsNone(night_levels(load_config(self.file)))
        self.assertEqual(self.sent[-1], "auto")

    def test_a_light_room_is_refused(self) -> None:
        self.calibrate(value=120)
        for _ in range(3):
            self.step()
        self.assertIn("the room is light", self.viewer.status.get())
        self.assertIsNone(night_levels(load_config(self.file)))

    def test_pc_starts_over_and_ticks_wait_while_measuring(self) -> None:
        self.viewer.night.set("pc")
        self.calibrate()
        self.viewer._night_keeper.mode = "night"
        self.viewer._night_tick(bytes([10]) * (32 * 18 * 3), 32, 18)
        self.assertEqual(self.viewer._night_keeper.mode, "night")
        for _ in range(3):
            self.step()
        self.assertIsNone(self.viewer._night_keeper.mode)

    def test_a_reconnect_ends_the_measurement_and_restores_the_mode(self) -> None:
        self.calibrate()
        sent: list[str] = []

        class Other:
            def set_image(inner, setup) -> None:
                sent.append(setup.mode)

        self.viewer.session = Other()
        self.step()
        self.assertIsNone(self.viewer._calibrating)
        self.assertIn("disconnected", self.viewer.status.get())
        self.assertEqual(sent, ["auto"])

    def test_a_refused_colour_send_measures_nothing(self) -> None:
        class Refusing:
            def set_image(inner, setup) -> None:
                raise OSError("refused")

        self.viewer.session = Refusing()
        self.calibrate()
        self.assertIsNone(self.viewer._calibrating)
        # No sample: at most the read-back of the refused change (#155).
        self.assertEqual(
            [fn for fn in self.scheduled if fn != self.viewer._reread_hardware], []
        )
        self.assertEqual(self.viewer.status.get(), "refused")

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
