import contextlib
import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest import mock

from mipc_local.aim import HOME_STEP, STEP_X, STEP_Y, Aim, steps_to
from mipc_local.app import PATROL_DWELL_MS, Viewer
from mipc_local.config import load_config, save_config, stored_spots


class Camera:
    """A pan and tilt that keeps no position, like the owner's (#133).

    Steps are relative and stop at the corner (0, 0) and at the far
    ends. The picture moves for a second after a step that turned it.
    """

    def __init__(self, at=(420, 100), far=(700, 200), lag=0.0) -> None:
        # The picture shows a move this many seconds late.
        self.lag = lag
        self.at = at
        self.far = far
        self.calls: list[tuple] = []
        self.moved_at = -100.0
        self.clock = 0.0
        self.fail = False

    def nudge(self, x: int, y: int) -> None:
        if self.fail:
            raise RuntimeError("timed out")
        self.calls.append(("nudge", x, y))
        new = (
            min(max(self.at[0] + x, 0), self.far[0]),
            min(max(self.at[1] + y, 0), self.far[1]),
        )
        if new != self.at:
            self.moved_at = self.clock
        self.at = new

    def motion(self) -> int:
        since = self.clock - self.moved_at
        return 60 if self.lag <= since < self.lag + 1.0 else 0


class AimTests(unittest.TestCase):
    def test_steps_stay_small_and_add_up(self) -> None:
        for dx, dy in ((0, 0), (20, 0), (151, 0), (300, 90), (-601, 46), (7, -200)):
            steps = steps_to(dx, dy)
            self.assertEqual(
                (sum(s[0] for s in steps), sum(s[1] for s in steps)), (dx, dy)
            )
            for x, y in steps:
                self.assertLessEqual(abs(x), STEP_X)
                self.assertLessEqual(abs(y), STEP_Y)
        self.assertEqual(steps_to(0, 0), [])
        self.assertEqual(len(steps_to(300, 0)), 2)

    def test_the_corner_is_a_stop(self) -> None:
        aim = Aim()
        aim.add(20, 20)
        self.assertIsNone(aim.at)
        aim.home()
        aim.add(-20, 30)
        self.assertEqual(aim.at, (0, 30))
        aim.lose()
        self.assertIsNone(aim.at)
        self.assertLess(HOME_STEP[0], 0)
        self.assertLess(HOME_STEP[1], 0)

    def test_stored_spots_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "config.json"
            save_config(file, "h", "u", spots={1: (100, 0), 4: (300, 45)})
            self.assertEqual(stored_spots(load_config(file)), {1: (100, 0), 4: (300, 45)})
            save_config(file, "h", "u", step=40, far=(700, 200))
            # A save about something else keeps them all.
            save_config(file, "h", "u", alert=True)
            loaded = load_config(file)
            self.assertEqual(stored_spots(loaded), {1: (100, 0), 4: (300, 45)})
            self.assertEqual(loaded["move_step"], 40)
            self.assertEqual(loaded["pan_range"], [700, 200])
        bad = {"positions": {
            "1": [1, 2], "0": [1, 1], "5": [1, 1], "x": [1, 1], "2": [-1, 3],
            "3": [True, 1], "4": [1, 2, 3],
        }}
        self.assertEqual(stored_spots(bad), {1: (1, 2)})
        self.assertEqual(stored_spots({"positions": [1, 2]}), {})
        from mipc_local.config import move_step, pan_range

        self.assertEqual(move_step({}), 20)
        self.assertEqual(move_step({"move_step": 40}), 40)
        self.assertEqual(move_step({"move_step": True}), 20)
        self.assertEqual(pan_range({"pan_range": [700, 200]}), (700, 200))
        for bad_range in ([0, 5], [1], [True, 3], "x"):
            self.assertIsNone(pan_range({"pan_range": bad_range}))


class ViewerPositionTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.file = Path(self.folder.name) / "config.json"
        self.viewer = Viewer(self.root, config_file=self.file)
        self.camera = Camera()
        self.viewer.session = self.camera
        # A clock and a queue for the window's timers, run by hand.
        self.clock = 0.0
        self.live = True
        self.queue: list[tuple[float, int, object]] = []
        self.ids = 0
        self.viewer._now = lambda: self.clock
        self.viewer.root.after = self.after
        self.viewer.root.after_cancel = self.cancel

    def tearDown(self) -> None:
        # A test may close the window itself.
        with contextlib.suppress(tk.TclError):
            self.root.destroy()
        self.folder.cleanup()

    def after(self, ms, fn):
        self.ids += 1
        self.queue.append((self.clock + ms / 1000, self.ids, fn))
        return str(self.ids)

    def cancel(self, job) -> None:
        self.queue = [item for item in self.queue if str(item[1]) != str(job)]

    def drain(self, limit: float = 300.0, until=None) -> None:
        """Run timers in time order until none is left, the limit, or until()."""
        while self.queue and not (until is not None and until()):
            self.queue.sort(key=lambda item: (item[0], item[1]))
            when, _id, fn = self.queue.pop(0)
            if when > limit:
                self.queue.insert(0, (when, _id, fn))
                return
            self.clock = max(self.clock, when)
            self.camera.clock = self.clock
            if self.live:
                self.viewer._frame_at = self.clock
            self.viewer._motion_pct = self.camera.motion()
            self.viewer._route_pct = self.camera.motion()
            fn()

    def nudges(self) -> int:
        return len(self.camera.calls)

    def test_store_needs_the_corner_first(self) -> None:
        self.viewer.store_position(1)
        self.assertIn("not known yet", self.viewer.status.get())
        self.assertEqual(self.viewer._spots, {})

    def test_find_corner_store_and_go(self) -> None:
        self.viewer.find_corner()
        self.drain()
        self.assertEqual(self.camera.at, (0, 0))
        self.assertEqual(self.viewer._aim.at, (0, 0))
        self.assertIn("At the corner", self.viewer.status.get())
        # Two corner steps moved, the third did not: it stopped there.
        self.assertEqual(self.nudges(), 3)
        for _ in range(5):
            self.viewer.nudge(20, 0)
        self.viewer.store_position(1)
        self.viewer.nudge(0, 20)
        self.viewer.nudge(0, 20)
        self.viewer.store_position(2)
        self.assertEqual(self.viewer._spots, {1: (100, 0), 2: (100, 40)})
        self.assertIn("Stored: 1, 2", self.viewer.status.get())
        self.assertEqual(
            json.loads(self.file.read_text(encoding="utf-8"))["positions"],
            {"1": [100, 0], "2": [100, 40]},
        )
        # The camera turns by itself; Go still lands, from the corner.
        self.camera.at = (650, 180)
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(self.camera.at, (100, 0))
        self.assertEqual(self.viewer.status.get(), "At position 1")
        self.viewer.go_position(2)
        self.drain()
        self.assertEqual(self.camera.at, (100, 40))
        self.assertEqual(self.viewer._aim.at, (100, 40))

    def test_go_far_takes_small_steps(self) -> None:
        self.viewer._spots = {3: (640, 170)}
        self.viewer.go_position(3)
        self.drain()
        self.assertEqual(self.camera.at, (640, 170))
        outward = [c for c in self.camera.calls if c[1] >= 0 and c[2] >= 0]
        self.assertTrue(all(c[1] <= STEP_X and c[2] <= STEP_Y for c in outward))

    def test_without_the_picture_the_corner_takes_fixed_steps(self) -> None:
        from mipc_local.aim import BLIND_HOME_STEPS

        self.live = False
        self.viewer._frame_at = -100.0
        self.viewer._spots = {1: (100, 20)}
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(self.camera.at, (100, 20))
        homing = [c for c in self.camera.calls if (c[1], c[2]) == HOME_STEP]
        self.assertEqual(len(homing), BLIND_HOME_STEPS)

    def test_empty_slot_and_no_connection(self) -> None:
        self.viewer.go_position(2)
        self.assertEqual(
            self.viewer.status.get(), "Position 2 is not stored. Store it first"
        )
        self.viewer.session = None
        self.viewer.go_position(2)
        self.viewer.find_corner()
        self.viewer.store_position(2)
        self.assertEqual(self.viewer.status.get(), "Connect first")
        self.assertEqual(self.camera.calls, [])

    def test_a_hand_move_stops_a_go_and_forgets_the_aim(self) -> None:
        self.viewer._spots = {1: (300, 90)}
        self.viewer.go_position(1)
        sent = self.nudges()
        self.viewer.nudge(-20, 0)
        self.drain()
        self.assertEqual(self.nudges(), sent + 1)
        self.assertIsNone(self.viewer._aim.at)
        self.viewer.store_position(1)
        self.assertIn("not known yet", self.viewer.status.get())

    def test_store_waits_for_a_move_to_end(self) -> None:
        self.viewer.find_corner()
        self.viewer.store_position(1)
        self.assertIn("Wait until the camera stops", self.viewer.status.get())
        self.drain()
        self.viewer.store_position(1)
        self.assertEqual(self.viewer._spots, {1: (0, 0)})

    def test_a_failed_step_says_why(self) -> None:
        self.viewer._spots = {1: (100, 0)}
        self.camera.fail = True
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(self.viewer.status.get(), "timed out")
        self.assertIsNone(self.viewer._route)
        self.assertIsNone(self.viewer._aim.at)

    def test_spots_load_from_the_config(self) -> None:
        save_config(self.file, "", "", spots={2: (40, 0)})
        root = tk.Tk()
        root.withdraw()
        try:
            other = Viewer(root, config_file=self.file)
            self.assertEqual(other._spots, {2: (40, 0)})
            self.assertIsNone(other._aim.at)
        finally:
            root.destroy()

    def test_store_offers_each_slot_and_the_corner_in_a_menu(self) -> None:
        with mock.patch("tkinter.Menu.tk_popup") as popup:
            self.viewer._store_menu()
        popup.assert_called_once()
        menu = self.viewer._store_choices
        labels = [
            menu.entrycget(i, "label")
            for i in range(menu.index("end") + 1)
            if menu.type(i) == "command"
        ]
        self.assertEqual(
            labels,
            [
                "Find the corner (once after Connect)",
                "Calibrate: find every stop (a few minutes)",
            ]
            + [f"Store this view as position {n}" for n in range(1, 5)],
        )
        menu.invoke(0)
        self.assertEqual(self.camera.calls[0][1:], HOME_STEP)
        self.viewer.session = None
        self.viewer._store_menu()
        self.assertEqual(self.viewer.status.get(), "Connect first")

    def test_a_store_result_outlives_the_watch_line(self) -> None:
        self.viewer._aim.home()
        self.viewer.store_position(2)
        said = self.viewer.status.get()
        self.assertTrue(said.startswith("Position 2 stored"))
        frame = (bytes(64 * 36 * 3), 64, 36, 14.0, 14.0)
        self.viewer._latest = frame
        self.viewer._paint_latest(self.viewer._watch_gen)
        self.assertEqual(self.viewer.status.get(), said)

    def test_patrol_needs_two_positions(self) -> None:
        self.viewer._spots = {2: (10, 0)}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.assertFalse(self.viewer.patrol.get())
        self.assertIn("two or more", self.viewer.status.get())
        self.assertEqual(self.camera.calls, [])

    def test_patrol_visits_each_position_and_stays(self) -> None:
        self.viewer._spots = {1: (100, 0), 3: (200, 45)}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        visits = []
        for _ in range(3):
            self.drain(until=lambda: self.viewer.status.get().startswith("Patrol: At"))
            visits.append(self.camera.at)
            # Arrived, then the stay: no step for the dwell.
            sent = self.nudges()
            self.drain(limit=self.clock + PATROL_DWELL_MS / 1000 - 0.5)
            self.assertEqual(self.nudges(), sent)
            self.drain(until=lambda: self.nudges() > sent)
        self.assertEqual(visits, [(100, 0), (200, 45), (100, 0)])
        self.viewer.patrol.set(False)
        self.viewer._apply_patrol()
        self.assertEqual(self.viewer.status.get(), "Patrol off")
        sent = self.nudges()
        self.drain()
        self.assertEqual(self.nudges(), sent)

    def test_a_hand_go_or_move_ends_patrol(self) -> None:
        self.viewer._spots = {1: (100, 0), 2: (200, 0)}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.viewer.go_position(2)
        self.assertFalse(self.viewer.patrol.get())
        self.drain()
        self.assertEqual(self.camera.at, (200, 0))
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.viewer.nudge(20, 0)
        self.assertFalse(self.viewer.patrol.get())

    def test_patrol_stops_for_a_new_session(self) -> None:
        self.viewer._spots = {1: (100, 0), 2: (200, 0)}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.viewer.session = Camera()
        self.drain()
        self.assertFalse(self.viewer.patrol.get())

    def test_connect_starts_without_patrol_or_aim(self) -> None:
        self.viewer._spots = {1: (100, 0), 2: (200, 0)}
        self.viewer._aim.home()
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.viewer._load_positions()
        self.assertFalse(self.viewer.patrol.get())
        self.assertIsNone(self.viewer._patrol_job)
        self.assertIsNone(self.viewer._route)
        self.assertIsNone(self.viewer._aim.at)

    def test_close_stops_patrol_and_moves(self) -> None:
        self.viewer._spots = {1: (100, 0), 2: (200, 0)}
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        with mock.patch.object(self.viewer, "_stop_patrol") as stop:
            self.viewer._close()
        stop.assert_called_once()
        self.assertIsNone(self.viewer._route)

    def test_arrow_keys(self) -> None:
        entry = ttk.Entry(self.root)
        typed = mock.Mock(widget=entry)
        self.assertIsNone(self.viewer._arrow(typed, (0, 1)))
        self.assertEqual(self.camera.calls, [])
        stage = mock.Mock(widget=self.viewer.stage)
        self.assertEqual(self.viewer._arrow(stage, (-1, 0)), "break")
        self.assertEqual(self.camera.calls, [("nudge", -20, 0)])
        self.viewer._nudging = True
        self.viewer._arrow(stage, (1, 0))
        self.assertEqual(len(self.camera.calls), 1)
        self.viewer._nudging = False
        self.assertIn("<Key-Left>", self.root.bind())

    def test_move_step_is_chosen_and_kept(self) -> None:
        self.assertEqual(self.viewer.move_step.get(), "Step 20")
        self.viewer.move_step.set("Step 80")
        self.viewer._apply_step()
        self.viewer.step(0, -1)
        self.viewer._web_action("nudge", {"value": "left"})
        self.assertEqual(
            self.camera.calls, [("nudge", 0, -80), ("nudge", -80, 0)]
        )
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8"))["move_step"], 80)
        root = tk.Tk()
        root.withdraw()
        try:
            self.assertEqual(Viewer(root, config_file=self.file).move_step.get(), "Step 80")
        finally:
            root.destroy()
        # The box hands the keys back, so the arrows move the camera.
        with mock.patch.object(self.viewer.stage, "focus_set") as focus:
            self.viewer._apply_step()
        focus.assert_called_once()
        # A value that is not offered falls back to the default.
        self.viewer.move_step.set("Step 7")
        self.viewer._apply_step()
        self.assertEqual(self.viewer.move_step.get(), "Step 20")

    def test_calibrate_finds_every_stop_and_goes_to_the_middle(self) -> None:
        self.viewer._frame_at = self.clock
        self.viewer.calibrate()
        self.drain()
        far = self.viewer._aim.far
        # Within one small step of the real stops (700, 200).
        # Within half a small step of the real stops (700, 200).
        self.assertLessEqual(abs(far[0] - 700), 20)
        self.assertLessEqual(abs(far[1] - 200), 8)
        self.assertTrue(self.viewer.status.get().startswith("Calibrated: pan 0 to"))
        self.assertLessEqual(abs(self.camera.at[0] - 350), 40)
        self.assertLessEqual(abs(self.camera.at[1] - 100), 15)
        self.assertEqual(
            json.loads(self.file.read_text(encoding="utf-8"))["pan_range"], list(far)
        )
        # The count now stops at the far end too.
        self.viewer._aim.at = far
        self.viewer._aim.add(500, 500)
        self.assertEqual(self.viewer._aim.at, far)

    def test_a_lagging_picture_does_not_fake_the_corner(self) -> None:
        self.camera.lag = 2.0
        self.viewer.find_corner()
        self.drain()
        self.assertEqual(self.camera.at, (0, 0))

    def test_calibrate_stops_when_the_picture_goes(self) -> None:
        self.viewer._frame_at = self.clock
        self.viewer._aim.far = (500, 150)
        self.viewer.calibrate()
        self.drain(until=lambda: self.viewer._route is not None and self.viewer._route["phase"] == "x")
        self.live = False
        self.viewer._frame_at = -100.0
        self.drain()
        self.assertIn("the picture is gone", self.viewer.status.get())
        right = [c for c in self.camera.calls if c[1:] == (40, 0)]
        self.assertLessEqual(len(right), 1)
        # The range it had before stays.
        self.assertEqual(self.viewer._aim.far, (500, 150))

    def test_a_failure_on_the_way_out_forgets_the_aim(self) -> None:
        self.viewer._spots = {1: (300, 90)}
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is not None and self.viewer._route["phase"] == "out")
        self.camera.fail = True
        self.drain()
        self.assertIsNone(self.viewer._aim.at)
        self.camera.fail = False
        self.viewer._spots = {1: (300, 90)}
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is not None and self.viewer._route["phase"] == "out")
        self.viewer._route_cancel()
        self.assertIsNone(self.viewer._aim.at)

    def test_a_failed_hand_move_forgets_the_aim(self) -> None:
        self.viewer._aim.home()
        self.camera.fail = True
        self.viewer.nudge(20, 0)
        self.assertIsNone(self.viewer._aim.at)

    def test_store_waits_for_a_hand_move(self) -> None:
        self.viewer._aim.home()
        self.viewer._nudging = True
        self.viewer.store_position(1)
        self.assertEqual(self.viewer._spots, {})
        self.viewer._nudging = False

    def test_calibrate_needs_the_picture(self) -> None:
        self.viewer._frame_at = -100.0
        self.viewer.calibrate()
        self.assertIn("tick Watch first", self.viewer.status.get())
        self.assertEqual(self.camera.calls, [])

    def test_calibrate_without_any_stop_gives_up(self) -> None:
        from mipc_local.aim import CAL_MAX_STEPS

        self.camera.far = (100_000, 200)
        self.viewer._frame_at = self.clock
        self.viewer.calibrate()
        self.drain()
        self.assertIn("found no stop", self.viewer.status.get())
        self.assertIsNone(self.viewer._aim.far)
        right = [c for c in self.camera.calls if c[1:] == (40, 0)]
        self.assertEqual(len(right), CAL_MAX_STEPS)

    def test_picture_keeps_its_height(self) -> None:
        self.root.deiconify()
        self.root.update()
        self.assertGreaterEqual(self.viewer.stage.winfo_height(), 115)
        self.root.withdraw()

    def test_web_position(self) -> None:
        self.viewer._spots = {4: (20, 0)}
        self.viewer._web_action("position", {"value": "4"})
        self.viewer._web_action("position", {"value": "9"})
        self.viewer._web_action("position", {"value": "x"})
        self.viewer._web_action("position", {"value": "²"})
        self.drain()
        self.assertEqual(self.camera.at, (20, 0))


if __name__ == "__main__":
    unittest.main()
