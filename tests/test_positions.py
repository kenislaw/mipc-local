import contextlib
import json
import math
import re
import tempfile
import tkinter as tk
import unittest
from collections.abc import Callable
from pathlib import Path
from tkinter import ttk
from unittest import mock

from mipc_local.aim import STEP_X, STEP_Y, Aim, steps_to
import mipc_local.app as app_module
from mipc_local.app import FEED_AHEAD_S, FEED_PIECE_S, FEED_SPEED, PATROL_DWELL_MS, Viewer
from mipc_local.config import load_config, save_config, stored_spots
from mipc_local.vision import lead_thumb


def _world():
    """A textured room, larger than the view, for picture matching."""
    import random

    from PIL import Image, ImageDraw

    rng = random.Random(11)
    world = Image.new("L", (1300, 560), 128)
    draw = ImageDraw.Draw(world)
    for _ in range(900):
        x, y = rng.randrange(1300), rng.randrange(560)
        w, h = rng.randrange(8, 70), rng.randrange(8, 50)
        draw.rectangle((x, y, x + w, y + h), fill=rng.randrange(256))
    return world


WORLD = _world()

# The gear play measured on the owner's camera, and the viewer's slack.
from mipc_local.app import SLACK_STEPS as SLACK  # noqa: E402


# WORLD never changes: each view of it is drawn once per run.
_VIEWS: dict[tuple[int, int], bytes] = {}


class Camera:
    """A pan and tilt that keeps no position, like the owner's (#133).

    Steps are relative and stop at the corner (0, 0) and at the far
    ends. The picture moves for a second after a step that turned it.
    """

    def __init__(
        self,
        at=(420, 100),
        far=(700, 200),
        lag=0.0,
        nadir=0,
        gain=1.0,
        speed=10_000.0,
        play=(0, 0),
    ) -> None:
        # Steps per second. A move runs for its whole length, against a
        # stop too, and a move sent while one runs waits behind it.
        self.speed = speed
        self.busy_until = 0.0
        self.queued = 0
        self.windows: list[tuple[float, float]] = []
        # A motor that turns this share of each step it is sent.
        self.gain = gain
        # Gear play: a step that turns an axis back loses this many steps
        # on it first, as the owner's camera does (#203).
        self.play = play
        self.way = [0, 0]
        # Below this tilt the camera looks down at a desk: a pan there
        # barely changes the picture, as on the owner's camera (#135).
        self.nadir = nadir
        self.panned_low = False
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
        if self.clock < self.busy_until:
            self.queued += 1
        start = max(self.clock, self.busy_until)
        self.busy_until = start + max(abs(x), abs(y)) / self.speed
        turn = [x, y]
        for axis in (0, 1):
            way = (turn[axis] > 0) - (turn[axis] < 0)
            if way and self.way[axis] == -way:
                turn[axis] = way * max(0, abs(turn[axis]) - self.play[axis])
            if way:
                self.way[axis] = way
        x, y = round(turn[0] * self.gain), round(turn[1] * self.gain)
        new = (
            min(max(self.at[0] + x, 0), self.far[0]),
            min(max(self.at[1] + y, 0), self.far[1]),
        )
        if new != self.at:
            self.moved_at = start
            travel = max(abs(new[0] - self.at[0]), abs(new[1] - self.at[1]))
            # The picture shows the move while it runs, and the meter
            # holds it for a second after.
            self.windows.append((start, start + travel / self.speed + 1.0))
            self.panned_low = new[1] == self.at[1] and new[1] < self.nadir
        self.at = new

    def frame(self) -> tuple[bytes, int, int]:
        """The view: one world pixel per step; up moves the view up."""
        x0 = 50 + self.at[0]
        y0 = 30 + (self.far[1] - self.at[1])
        # The same place is drawn many times while a move settles (#176).
        view = _VIEWS.get((x0, y0))
        if view is None:
            picture = WORLD.crop((x0, y0, x0 + 480, y0 + 270)).resize((320, 180))
            view = _VIEWS[(x0, y0)] = picture.convert("RGB").tobytes()
        return view, 320, 180

    def turning_frame(self) -> tuple[bytes, int, int]:
        """The view as the stream shows it: ``lag`` s late, and a few
        pixels on each time while a move runs, as a turning picture is
        (#280). The meter's hold is not part of the turn."""
        seen = self.clock - self.lag
        for a, b in self.windows:
            if a <= seen < b - 1.0:
                x0 = 50 + self.at[0] - 4 * (int((seen - a) * 30) % 6)
                y0 = 30 + (self.far[1] - self.at[1])
                picture = WORLD.crop((x0, y0, x0 + 480, y0 + 270)).resize((320, 180))
                return picture.convert("RGB").tobytes(), 320, 180
        return self.frame()

    def motion(self) -> int:
        if self.panned_low:
            return 3
        seen = self.clock - self.lag
        return 60 if any(a <= seen < b for a, b in self.windows[-4:]) else 0


class LagCamera(Camera):
    """The picture itself, not just the meter, shows each move ``lag`` s
    late (#194 review)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.history = [(-100.0, self.at)]

    def nudge(self, x, y):
        super().nudge(x, y)
        self.history.append((self.moved_at, self.at))

    def frame(self):
        seen = self.clock - self.lag
        shown = self.history[0][1]
        for t, at in self.history:
            if t <= seen:
                shown = at
        real, self.at = self.at, shown
        try:
            return super().frame()
        finally:
            self.at = real


class LineCamera(LagCamera):
    """The owner's camera as the footage shows it (#210 review): both axes
    along one straight line, ending together, at 74 steps a second along
    the line, or 30.5 when it is steeper than one tilt step in three."""

    def nudge(self, x, y):
        import math

        self.calls.append(("nudge", x, y))
        if self.clock < self.busy_until:
            self.queued += 1
        start = max(self.clock, self.busy_until)
        planned = math.hypot(x, y) / (30.5 if abs(y) * 3 > abs(x) else 74.0)
        self.busy_until = start + planned
        new = (
            min(max(self.at[0] + x, 0), self.far[0]),
            min(max(self.at[1] + y, 0), self.far[1]),
        )
        if new != self.at:
            self.moved_at = start
            share = max(
                abs(new[0] - self.at[0]) / max(1, abs(x)),
                abs(new[1] - self.at[1]) / max(1, abs(y)),
            )
            self.windows.append((start, start + share * planned + 1.0))
        self.at = new
        self.history.append((self.moved_at, self.at))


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
            # The tilt top is not kept: a ball camera has none (#205).
            self.assertEqual(loaded["pan_range"], [700])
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
        # Any five from 5 to 80 (#213); anything else is the default.
        self.assertEqual(move_step({"move_step": 5}), 5)
        self.assertEqual(move_step({"move_step": 35}), 35)
        self.assertEqual(move_step({"move_step": 80}), 80)
        for bad in (7, 0, -5, 85, 35.0, "35", None, False):
            self.assertEqual(move_step({"move_step": bad}), 20, bad)
        self.assertEqual(pan_range({"pan_range": [700, 200]}), (700, None))
        self.assertEqual(pan_range({"pan_range": [700]}), (700, None))
        from mipc_local.config import view_scale

        self.assertEqual(view_scale({"view_scale": [-0.2, 0.25]}), (-0.2, 0.25))
        for bad_scale in ([0, 1], [9, 1], [True, 1], [1], "x", [0.01, 1]):
            self.assertIsNone(view_scale({"view_scale": bad_scale}))
        for bad_range in ([0, 5], [], [1, 2, 3], [True, 3], "x"):
            self.assertIsNone(pan_range({"pan_range": bad_range}))


class ShareTests(unittest.TestCase):
    def frames(self):
        import random

        rng = random.Random(5)
        width, height = 320, 192
        base = bytes(rng.randrange(256) for _ in range(width * height * 3))
        return width, height, base

    def test_a_pan_changes_most_of_the_picture(self) -> None:
        from mipc_local.app import PAN_SHARE
        from mipc_local.play import changed_share

        width, height, base = self.frames()
        row = width * 3
        # The picture shifted 40 px left, as a pan would move it.
        panned = b"".join(
            base[y * row + 120 : (y + 1) * row] + base[y * row : y * row + 120]
            for y in range(height)
        )
        self.assertGreaterEqual(changed_share(base, panned, width, height), PAN_SHARE)

    def test_the_clock_or_a_person_is_not_a_pan(self) -> None:
        from mipc_local.app import PAN_SHARE
        from mipc_local.play import ShareMeter, changed_share

        width, height, base = self.frames()
        clock = bytearray(base)
        # New digits in the corner and a person-sized block: every pixel
        # in them changes, but they are a small part of the picture.
        for y in range(0, 24):
            for x in range(0, 120):
                i = (y * width + x) * 3
                clock[i : i + 3] = bytes(255 - v for v in clock[i : i + 3])
        for y in range(60, 140):
            for x in range(200, 240):
                i = (y * width + x) * 3
                clock[i : i + 3] = bytes(3)
        share = changed_share(base, bytes(clock), width, height)
        self.assertGreater(share, 0)
        self.assertLess(share, PAN_SHARE)
        meter = ShareMeter()
        meter.read(base, 0.0, width, height)
        self.assertEqual(meter.read(bytes(clock), 0.6, width, height), share)
        self.assertEqual(changed_share(None, base, width, height), 0)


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
        # The fake camera has no gear play unless a test gives it some.
        self.viewer._slack = (0, 0)
        # A clock and a queue for the window's timers, run by hand.
        self.clock = 0.0
        self.live = True
        self.queue: list[tuple[float, int, object]] = []
        self.ids = 0
        self.viewer._now = lambda: self.clock
        self.viewer.root.after = self.after
        self.viewer.root.after_cancel = self.cancel
        # Route moves go out whole unless a test turns pieces on (#231):
        # the step logic is tested apart from how a step is sent.
        self._feed_patch = mock.patch.object(app_module, "FEED_LONGEST_S", float("inf"))
        self._feed_patch.start()
        self.addCleanup(self._feed_patch.stop)

    def _pieces_on(self) -> None:
        self._feed_patch.stop()

    def _line_camera(
        self, far: tuple[int, int] = (700, 200)
    ) -> list[tuple[float, float, tuple[int, int]]]:
        """The owner's camera from (100, 100); each send with its time and
        when the camera was due to be free."""
        self.camera = LineCamera(at=(100, 100), far=far)
        self.viewer.session = self.camera
        self.viewer._aim.far = (far[0], None)
        self.viewer._aim.at = (100, 100)
        self.viewer._speed = (70.0, 30.0)
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        sends: list[tuple[float, float, tuple[int, int]]] = []
        real = self.camera.nudge

        def nudge(x: int, y: int) -> None:
            sends.append((self.camera.clock, self.camera.busy_until, (x, y)))
            real(x, y)

        self.camera.nudge = nudge
        return sends

    def tearDown(self) -> None:
        # A test may close the window itself.
        with contextlib.suppress(tk.TclError):
            self.root.destroy()
        self.folder.cleanup()

    def after(self, ms, fn):
        self.ids += 1
        # after_idle comes here as "idle": at once, in turn.
        delay = 0.0 if ms == "idle" else ms / 1000
        self.queue.append((self.clock + delay, self.ids, fn))
        return str(self.ids)

    def cancel(self, job) -> None:
        self.queue = [item for item in self.queue if str(item[1]) != str(job)]

    def drain(self, limit: float = 3000.0, until=None) -> None:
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
            if self.live and callable(getattr(self.camera, "frame", None)):
                self.viewer._last_frame = self.camera.frame()
            self._stream_to(when)
            fn()

    def _stream_to(self, when: float) -> None:
        """The stream's frames up to ``when``, 15 a second, into the
        move's own timer, as _watch_frame feeds them (#280)."""
        route = self.viewer._route
        turn = route.get("turn") if route is not None else None
        if turn is not getattr(self, "_turn", None):
            self._turn, self._frame_t = turn, self.clock
        if turn is None or not self.live or not callable(getattr(self.camera, "frame", None)):
            return
        now = self.camera.clock
        while self._frame_t + 1 / 15 <= when:
            self._frame_t += 1 / 15
            self.camera.clock = self._frame_t
            # A camera that draws its own view keeps it.
            own = not hasattr(self.camera, "turning_frame") or type(self.camera).frame is not Camera.frame
            frame = self.camera.frame() if own else self.camera.turning_frame()
            turn.feed(lead_thumb(*frame), self._frame_t)
        self.camera.clock = now

    def nudges(self) -> int:
        return len(self.camera.calls)

    def test_store_needs_the_corner_first(self) -> None:
        self.viewer.store_position(1)
        self.assertIn("not known yet", self.viewer.status.get())
        self.assertEqual(self.viewer._spots, {})

    def test_go_far_takes_small_steps(self) -> None:
        self.viewer._spots = {3: (640, 170)}
        self.viewer.go_position(3)
        self.drain()
        self.assertEqual(self.camera.at, (640, 170))
        outward = [c for c in self.camera.calls if c[1] >= 0 and c[2] >= 0]
        self.assertTrue(all(c[1] <= STEP_X and c[2] <= STEP_Y for c in outward))

    def test_go_after_calibrate_is_one_move(self) -> None:
        self.viewer._aim.far = (440, 44)
        self.viewer._aim.at = (350, 27)
        self.camera.at = (350, 27)
        self.viewer._speed = (54.0, 28.7)
        self.viewer._spots = {1: (100, 27)}
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(self.camera.at, (100, 27))
        self.assertEqual(self.camera.calls[0][1:3], (-250, 0))

    def test_one_move_waits_for_the_whole_turn(self) -> None:
        self.viewer._aim.far = (440, 44)
        self.viewer._aim.at = (350, 27)
        self.camera.at = (350, 27)
        self.viewer._speed = (54.0, 28.7)
        self.viewer._spots = {1: (100, 27)}
        self.viewer.go_position(1)
        # 250 steps at 54 a second: still turning at 4.5 s.
        self.drain(limit=4.5)
        self.assertIsNotNone(self.viewer._route)

    def test_a_position_past_the_range_stops_at_the_range(self) -> None:
        self.viewer._aim.far = (440, 44)
        self.viewer._aim.at = (350, 27)
        self.camera.at = (350, 27)
        self.viewer._speed = (54.0, 28.7)
        self.viewer._spots = {1: (100_000, 999)}
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(self.camera.calls[0][1:3], (90, 17))
        self.assertEqual(self.viewer._aim.at, (440, 44))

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
        # Once the camera has run out the move it was sent.
        self.clock = self.viewer._free_at + 1.0
        self.viewer.store_position(1)
        self.assertIn("not known yet", self.viewer.status.get())

    def test_store_waits_for_a_move_to_end(self) -> None:
        self.viewer.find_corner()
        self.viewer.store_position(1)
        self.assertIn("Wait until the camera stops", self.viewer.status.get())
        self.drain()
        self.viewer.store_position(1)
        from mipc_local.aim import HOME_RAISE

        self.assertEqual(self.viewer._spots, {1: (0, HOME_RAISE)})

    def test_a_failed_step_says_why(self) -> None:
        self.viewer._spots = {1: (100, 0)}
        self.camera.fail = True
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(
            self.viewer.status.get(), "Going to position 1 failed: timed out"
        )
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

    def test_a_store_result_outlives_the_watch_line(self) -> None:
        self.viewer._aim.home()
        self.viewer.store_position(2)
        said = self.viewer.status.get()
        self.assertTrue(said.startswith("Position 2 stored"))
        frame = (bytes(64 * 36 * 3), 64, 36, 14.0, 14.0)
        self.viewer._latest = frame
        self.viewer._paint_latest(self.viewer._watch_gen)
        self.assertEqual(self.viewer.status.get(), said)

    def _shown_frames(self) -> list[tuple[float, int]]:
        """Each picture drawn, as (time, its number); frames are numbered
        by the value of their pixels."""
        shown: list[tuple[float, int]] = []
        real = self.viewer._present

        def present(image) -> None:
            shown.append((self.clock, image.getpixel((0, 0))[0]))
            real(image)

        self.viewer._present = present
        return shown

    def _arrive(self, number: int, at: float, rate: float = 15.0) -> None:
        """Frame ``number`` reaches the window at ``at``, through the real
        stream path; timers due before then run first."""
        self.drain(limit=at)
        self.clock = at
        self.viewer._latest = (bytes([number]) * (64 * 36 * 3), 64, 36, rate, rate)
        self.viewer._paint_latest(self.viewer._watch_gen)

    def test_frames_that_arrive_unevenly_are_shown_evenly(self) -> None:
        # The owner's stream at rest: frames about 55 ms apart, then a gap
        # of about 103 ms, at 15 a second in all (#245).
        shown = self._shown_frames()
        arrivals = [0.0, 0.055, 0.110, 0.165, 0.268, 0.323, 0.378, 0.433, 0.536]
        for number, at in enumerate(arrivals):
            self._arrive(number, at)
        self.drain()
        self.assertEqual([number for _, number in shown], list(range(len(arrivals))))
        gaps = [b - a for (a, _), (b, _) in zip(shown, shown[1:])]
        self.assertTrue(all(0.060 <= gap <= 0.070 for gap in gaps), gaps)
        # None is shown more than a frame interval after it came.
        for (when, number) in shown:
            self.assertLessEqual(when - arrivals[number], 1 / 15 + 0.002)

    def test_a_frame_never_waits_behind_another(self) -> None:
        shown = self._shown_frames()
        self._arrive(0, 0.0)
        # Three frames within 10 ms: each one shows the one before it.
        for number, at in ((1, 0.020), (2, 0.025), (3, 0.030)):
            self._arrive(number, at)
            self.assertEqual(shown[-1], (at, number - 1) if number > 1 else (0.0, 0))
        self.drain()
        self.assertEqual([number for _, number in shown], [0, 1, 2, 3])
        self.assertAlmostEqual(shown[-1][0], 0.030 + 1 / 15, places=3)

    def test_a_late_timer_does_not_push_the_next_frame_later(self) -> None:
        # Windows timers fire late; the next frame keeps the stream's pace.
        shown = self._shown_frames()
        self._arrive(0, 0.0)
        self._arrive(1, 0.010)
        self.queue = [(0.080, job, fn) for _, job, fn in self.queue]
        self._arrive(2, 0.100)
        self.drain()
        self.assertEqual([number for _, number in shown], [0, 1, 2])
        self.assertAlmostEqual(shown[1][0], 0.080, places=3)
        self.assertAlmostEqual(shown[2][0], 2 / 15, delta=0.001)

    def test_frames_are_shown_as_they_come_while_a_press_leads(self) -> None:
        # The lead places each picture as it comes (#211).
        shown = self._shown_frames()
        self._arrive(0, 0.0)
        with (
            mock.patch.object(self.viewer._lead, "leading", return_value=True),
            mock.patch.object(self.viewer._lead, "look", return_value=True),
        ):
            self._arrive(1, 0.010)
        self.assertEqual(shown, [(0.0, 0), (0.010, 1)])

    def test_a_press_shows_the_waiting_frame_first(self) -> None:
        # The lead starts from the newest picture: a frame waiting to be
        # shown evenly is drawn before the press moves it (#245).
        self.viewer._aim.at = (100, 100)
        self.viewer._view_scale = (-1.2, 1.2)
        self.viewer._speed = (70.0, 30.0)
        shown = self._shown_frames()
        self._arrive(0, 0.0)
        self._arrive(1, 0.010)
        self.assertEqual(shown, [(0.0, 0)])
        self.viewer._frame_at = self.clock
        self.viewer.nudge(5, 0)
        self.assertTrue(self.viewer._lead.leading())
        self.assertEqual(shown, [(0.0, 0), (0.010, 1)])
        self.assertIsNone(self.viewer._even_picture)

    def test_stopping_the_watch_drops_a_waiting_frame(self) -> None:
        shown = self._shown_frames()
        self._arrive(0, 0.0)
        self._arrive(1, 0.010)
        self.viewer._stop_watch()
        self.drain()
        self.assertEqual(shown, [(0.0, 0)])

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

    def test_a_held_arrow_key_keeps_the_camera_turning(self) -> None:
        # A key held down repeats its press with no release between: the
        # repeats top the camera's queue up as a held button does (#278).
        from mipc_local.app import HOLD_QUEUE_S

        self._hand()
        self.camera.speed = 70.0
        self.viewer._speed = (70.0, 30.0)
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        size = self.viewer._step_size()
        key = mock.Mock(widget=self.viewer.stage, keysym="Right")
        self.viewer._arrow(key, (1, 0))
        self.assertEqual(self.camera.calls, [("nudge", size, 0)])
        start = self.clock
        while self.clock < start + 2.0:
            self.clock += 0.033
            self.camera.clock = self.clock
            self.viewer._arrow(key, (1, 0))
            # Never more queued than HOLD_QUEUE_S and a step, or the first
            # Step.
            self.assertLessEqual(self.viewer._turn_left(), max(HOLD_QUEUE_S + 1 / 70.0, size / 70.0) + 1e-6)
            if self.clock > start + 0.3:
                self.assertGreater(self.camera.busy_until, self.clock)
        # Leading, so its frames are shown as they come.
        self.assertTrue(self.viewer._lead.leading())
        self.assertTrue(self.viewer._lead.steady)
        # Any key let go, a number pad digit too, or the keys going to
        # another window: the next press is a Step, not a top-up (#279
        # review).
        self.assertIn("<KeyRelease>", self.root.bind())
        self.assertIn("<FocusOut>", self.root.bind())
        # Shift let go mid-hold: still a hold (#279 review).
        self.viewer._arrow_up(mock.Mock(keysym="Shift_L"))
        self.assertEqual(self.viewer._key_down, "Right")
        self.viewer._arrow_up(mock.Mock(keysym="Right"))
        self.assertIsNone(self.viewer._key_down)
        # The keys gone to another window: no release will come.
        self.viewer._key_down = "Right"
        self.viewer._arrow_lost()
        sent = len(self.camera.calls)
        self.clock += 2.0
        self.camera.clock = self.clock
        self.viewer._arrow(key, (1, 0))
        self.assertEqual(self.camera.calls[sent:], [("nudge", size, 0)])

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
        self.assertEqual(self.viewer._step_slider.get(), 3)

    def test_step_slider_snaps_to_fives_and_saves_on_release(self) -> None:
        slider = self.viewer._step_slider
        self.assertEqual(str(slider.cget("takefocus")), "0")
        self.assertEqual(self.viewer.move_step.get(), "Step 20")
        # A drag stops between places: the slider snaps to the nearest five.
        slider.set(6.4)
        self.assertEqual(slider.get(), 6)
        self.assertEqual(self.viewer.move_step.get(), "Step 35")
        slider.set(99)
        self.assertEqual(self.viewer.move_step.get(), "Step 80")
        slider.set(-3)
        self.assertEqual(self.viewer.move_step.get(), "Step 5")
        # Upright beside the arrows, the largest step at the top (#228).
        self.assertEqual(str(slider.cget("orient")), "vertical")
        self.assertGreater(float(slider.cget("from")), float(slider.cget("to")))
        pad_texts = {
            str(child.cget("text"))
            for child in slider.master.master.winfo_children()
            if isinstance(child, ttk.Button)
        }
        self.assertTrue({"Up", "Down", "Left", "Right"} <= pad_texts)
        # A click in the trough above the thumb moves it up one place, as
        # Tk does it: 5 steps more. Tk counts an upright scale's top as -1.
        for _ in range(7):
            self.root.tk.call("ttk::scale::Increment", str(slider), -1)
        self.assertEqual(self.viewer.move_step.get(), "Step 40")
        # Nothing is saved while it moves, only when it is let go.
        self.assertFalse(self.file.exists())
        with mock.patch.object(self.viewer.stage, "focus_set") as focus:
            slider.event_generate("<ButtonRelease-1>")
        focus.assert_called_once()
        self.assertEqual(json.loads(self.file.read_text(encoding="utf-8"))["move_step"], 40)
        self.assertEqual(self.viewer.status.get(), "Arrows move 40 steps")
        # The keys went back to the picture: an arrow moves the camera.
        stage = mock.Mock(widget=self.viewer.stage)
        self.assertEqual(self.viewer._arrow(stage, (1, 0)), "break")
        self.assertEqual(self.camera.calls, [("nudge", 40, 0)])
        self.assertEqual(slider.get(), 7)
        # Given the keys some other way, it hands them straight back.
        with mock.patch.object(self.viewer.stage, "focus_set") as focus:
            slider.event_generate("<FocusIn>")
        focus.assert_called_once()

    def test_saved_step_is_read_back_and_a_bad_one_gives_the_default(self) -> None:
        save_config(self.file, "h", "u", step=35)
        self.assertEqual(load_config(self.file)["move_step"], 35)
        for saved, shown, place in ((35, "Step 35", 6), (33, "Step 20", 3), (35.5, "Step 20", 3)):
            with self.subTest(saved=saved):
                data = json.loads(self.file.read_text(encoding="utf-8"))
                data["move_step"] = saved
                self.file.write_text(json.dumps(data), encoding="utf-8")
                root = tk.Tk()
                root.withdraw()
                try:
                    viewer = Viewer(root, config_file=self.file)
                    self.assertEqual(viewer.move_step.get(), shown)
                    self.assertEqual(viewer._step_slider.get(), place)
                finally:
                    root.destroy()

    def test_calibrate_finds_every_stop_and_goes_to_the_middle(self) -> None:
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain()
        from mipc_local.aim import HOME_RAISE

        far = self.viewer._aim.far
        # Within one small step of the real right stop, 700. No tilt top:
        # a ball camera has none to find (#205).
        self.assertLessEqual(abs(far[0] - 700), 20)
        self.assertIsNone(far[1])
        self.assertTrue(self.viewer.status.get().startswith("Range measured: pan 0 to"))
        self.assertLessEqual(abs(self.camera.at[0] - 350), 40)
        self.assertEqual(self.camera.at[1], HOME_RAISE)
        self.assertEqual(self.viewer._aim.at, self.camera.at)
        self.assertEqual(
            json.loads(self.file.read_text(encoding="utf-8"))["pan_range"], [far[0]]
        )
        # The count stops at the right stop, and only there.
        self.viewer._aim.at = (far[0], 10)
        self.viewer._aim.add(500, 500)
        self.assertEqual(self.viewer._aim.at, (far[0], 510))

    def test_calibrate_pans_where_a_pan_shows(self) -> None:
        # The owner's run: at the corner the camera looks down at the
        # desk, and a pan there does not show in the picture.
        self.camera = Camera(nadir=60)
        self.viewer.session = self.camera
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain()
        far = self.viewer._aim.far
        self.assertIsNotNone(far, self.viewer.status.get())
        self.assertLessEqual(abs(far[0] - 700), 20)
        self._calibrated_right()
        self.assertLessEqual(abs(self.camera.at[0] - 350), 40)

    def test_a_long_go_is_not_judged_still_by_a_match_past_the_search(self) -> None:
        # 250 steps at 0.3 thumbnail px each are 75 px, past the search: a
        # "trusted" match of no shift between two views that do not
        # overlap must not undo the meter's verdict and lose the count
        # (#222).
        self.viewer._view_scale = (-0.3, 0.3)
        # With a motor speed a Go is one move, not 125-step parts.
        self.viewer._speed = (54.0, 28.7)
        self.viewer._aim.far = (700, None)
        self.viewer._aim.at = (300, 100)
        self.camera.at = (300, 100)
        self.viewer._spots = {1: (550, 100)}
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer._shift_from = lambda _before: (0, 0, 1.0, 10.0)
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is None)
        self.assertNotIn("did not move", self.viewer.status.get())
        self.assertEqual(self.viewer._aim.at, (550, 100))

    def test_a_long_go_the_meter_missed_is_confirmed_by_the_match(self) -> None:
        # Past the search a match may still confirm a move the meter did
        # not see (a plain ceiling, 20:01:28 on 2026-12-08); it only may
        # not deny one (#223 review).
        self.viewer._view_scale = (-0.3, 0.3)
        self.viewer._speed = (54.0, 28.7)
        self.viewer._aim.far = (700, None)
        self.viewer._aim.at = (300, 100)
        self.camera.at = (300, 100)
        self.viewer._spots = {1: (550, 100)}
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.camera.motion = lambda: 0
        self.viewer._shift_from = lambda _before: (50, 0, 1.0, 10.0)
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is None)
        self.assertNotIn("did not move", self.viewer.status.get())
        self.assertEqual(self.viewer._aim.at, (550, 100))

    def test_a_seek_past_the_reach_still_counts_a_plain_view(self) -> None:
        # A scale large enough to put the sweep's own steps past the reach
        # must not take the plain-view rescue from Measure range (#223).
        self._plain_below(60)
        self.viewer._view_scale = (-1.5, 1.5)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain(limit=5000)
        self._calibrated_right()

    def _stall_in_seek(self, seconds: float) -> None:
        self.viewer._frame_at = self.clock
        self.viewer._aim.far = (500, 150)
        self.viewer.measure_range()
        self.drain(until=lambda: self.viewer._route is not None and self.viewer._route["item"] == "seek_left")
        self.live = False
        stalled = self.clock
        self.drain(until=lambda: self.clock >= stalled + seconds or self.viewer._route is None)
        self.live = True
        self.drain()

    def test_a_short_stall_of_the_picture_is_waited_out(self) -> None:
        # The stream stopped for 1.8 s at 22:07:04 on 2026-12-08 and ended
        # a Measure range (#218).
        self._stall_in_seek(2.0)
        self._calibrated_right()
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        # No route end at all: the stall is waited out (#219 review).
        self.assertNotRegex(log, r"\d end ")

    def _stall_at_the_right_stop(self, into: float, seconds: float) -> None:
        blocked: list[float] = []
        real = self.camera.nudge

        def nudge(x: int, y: int) -> None:
            before = self.camera.at
            real(x, y)
            route = self.viewer._route
            if route is not None and route["item"] == "seek_right" and self.camera.at == before:
                blocked.append(self.clock)

        self.camera.nudge = nudge
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain(until=lambda: bool(blocked))
        start = blocked[0] + into
        self.drain(until=lambda: self.clock >= start)
        self.live = False
        self.drain(until=lambda: self.clock >= start + seconds or self.viewer._route is None)
        self.live = True
        self.drain()

    def test_a_stall_late_in_the_stop_step_keeps_the_range(self) -> None:
        # 1.5 s into the step and 2.9 s long, like 22:07:04 (#219 review):
        # past BLIND_WAIT_S, and past SEEK_STALL_S from the step's start
        # but not from the last frame.
        self._stall_at_the_right_stop(1.5, 2.9)
        self._calibrated_right()
        self.assertLessEqual(abs(self.viewer._aim.far[0] - 700), 20)

    def test_a_long_stall_still_ends_the_seek_and_logs_why(self) -> None:
        self._stall_in_seek(4.0)
        self.assertIn("the picture is gone", self.viewer.status.get())
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertIn("end RouteError: the picture is gone", log.splitlines()[-1])

    def test_a_lagging_picture_does_not_fake_the_corner(self) -> None:
        from mipc_local.aim import HOME_RAISE

        self.camera.lag = 2.0
        self.viewer.find_corner()
        self.drain()
        self.assertEqual(self.camera.at, (0, HOME_RAISE))

    def test_calibrate_stops_when_the_picture_goes(self) -> None:
        self.viewer._frame_at = self.clock
        self.viewer._aim.far = (500, 150)
        self.viewer.measure_range()
        self.drain(until=lambda: self.viewer._route is not None and self.viewer._route["item"] == "seek_left")
        self.live = False
        self.viewer._frame_at = -100.0
        self.drain()
        self.assertIn("the picture is gone", self.viewer.status.get())
        right = [c for c in self.camera.calls if c[1:] == (40, 0)]
        self.assertEqual(right, [])
        # The range it had before stays.
        self.assertEqual(self.viewer._aim.far, (500, 150))

    def test_a_failure_on_the_way_out_forgets_the_aim(self) -> None:
        self.viewer._spots = {1: (300, 90)}
        self.viewer._aim.at = (0, 60)
        self.camera.at = (0, 60)
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is not None and self.viewer._route["phase"] == "out")
        self.camera.fail = True
        self.drain()
        self.assertIsNone(self.viewer._aim.at)
        self.camera.fail = False
        self.viewer._spots = {1: (300, 90)}
        self.viewer._aim.at = (0, 60)
        self.camera.at = (0, 60)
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

    def test_every_move_is_logged(self) -> None:
        self.viewer.find_corner()
        self.drain()
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertIn("start 'Finding the corner'", log)
        self.assertIn("home step=(-700, -220)", log)
        self.assertIn("at the corner: count 0, 0", log)
        self.assertIn("done", log)

    def test_the_log_holds_no_address_or_serial(self) -> None:
        self.viewer._spots = {1: (100, 0)}

        def leak(_x: int, _y: int) -> None:
            raise RuntimeError(
                "HTTPConnectionPool(host='192.168.1.9'): /ccm/ccm_ptz_ctl.js"
                "?dsess_sn=TESTSERIAL0042&dsess_nid=nid-secret"
            )

        self.camera.nudge = leak
        self.viewer.go_position(1)
        self.drain()
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        for secret in ("192.168.1.9", "TESTSERIAL0042", "nid-secret"):
            self.assertNotIn(secret, log)
        self.assertIn("end RuntimeError", log)

    def test_the_log_holds_no_path_from_a_failed_save(self) -> None:
        # A save error carries the user's Windows path (#219 review).
        self.viewer._spots = {1: (100, 0)}
        self.viewer.go_position(1)
        path = r"C:\Users\SomeAccount\AppData\Roaming\mipc-local\config.json"
        self.viewer._route_end(self.viewer._route, PermissionError(13, "Permission denied", path))
        last = (self.file.parent / "moves.log").read_text(encoding="utf-8").splitlines()[-1]
        self.assertIn("end PermissionError: Permission denied", last)
        self.assertNotIn("SomeAccount", last)

    def test_a_new_move_during_calibrate_keeps_the_old_range(self) -> None:
        self.viewer._frame_at = self.clock
        self.viewer._aim.far = (500, 150)
        self.viewer.measure_range()
        self.drain(until=lambda: self.viewer._route is not None and self.viewer._route["item"] == "seek_left")
        self.viewer._spots = {1: (40, 0)}
        self.viewer.go_position(1)
        self.assertEqual(self.viewer._aim.far, (500, 150))

    def test_go_home_is_the_middle(self) -> None:
        self.viewer.go_home()
        self.assertIn("run Measure range", self.viewer.status.get())
        self.assertEqual(self.camera.calls, [])
        from mipc_local.aim import HOME_RAISE

        self.viewer._aim.far = (700, None)
        self.viewer.go_home()
        self.drain()
        self.assertEqual(self.camera.at, (350, HOME_RAISE))
        # Not known where it pointed: one move into the stops first (#209).
        self.assertEqual(self.camera.calls[0], ("nudge", -760, -220))
        # The range alone, with no measured speed: still split (#167).
        self.assertTrue(
            all(abs(c[1]) <= STEP_X and abs(c[2]) <= STEP_Y for c in self.camera.calls[1:])
        )
        self.assertEqual(self.viewer.status.get(), "At home, the middle of the pan range")
        # With positions stored, at their height: where the room shows.
        self.viewer._spots = {1: (100, 30), 2: (600, 40)}
        self.viewer.go_home()
        self.drain()
        self.assertEqual(self.camera.at, (350, 40))

    def test_restart_asks_then_forgets_the_aim(self) -> None:
        self.camera.restarts = 0

        def restart() -> None:
            self.camera.restarts += 1

        self.camera.restart = restart
        self.viewer._aim.home()
        with mock.patch("mipc_local.app.messagebox.askokcancel", return_value=False):
            self.viewer.restart_camera()
        self.assertEqual((self.camera.restarts, self.viewer._aim.at), (0, (0, 0)))
        with mock.patch("mipc_local.app.messagebox.askokcancel", return_value=True):
            self.viewer.restart_camera()
        self.assertEqual(self.camera.restarts, 1)
        self.assertIsNone(self.viewer._aim.at)
        self.assertIn("Find corner", self.viewer.status.get())

    def test_a_refused_restart_says_why(self) -> None:
        from mipc_local.hardware import HardwareError

        def refuse() -> None:
            raise HardwareError("err.busy")

        def dropped() -> None:
            raise ConnectionError("reset")

        self.camera.restart = refuse
        with mock.patch("mipc_local.app.messagebox.askokcancel", return_value=True):
            self.viewer.restart_camera()
        self.assertEqual(self.viewer.status.get(), "Restart refused: err.busy")
        self.camera.restart = dropped
        with mock.patch("mipc_local.app.messagebox.askokcancel", return_value=True):
            self.viewer.restart_camera()
        self.assertIn("Restart sent", self.viewer.status.get())

    def test_a_short_way_down_keeps_the_tilt_scale(self) -> None:
        # Starting low, the way down is two steps, the first a part step:
        # too few to size a tilt step (#206 review: 0.80 against 1.2). The
        # scale learned before stays, and the new pan scale is kept.
        self.camera = Camera(at=(420, 25))
        self.viewer.session = self.camera
        self.viewer._view_scale = (-0.5, 0.25)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain()
        self.assertTrue(self.viewer.status.get().startswith("Range measured"), self.viewer.status.get())
        kx, ky = self.viewer._view_scale
        self.assertAlmostEqual(kx, -0.2, delta=0.04)
        self.assertEqual(ky, 0.25)

    def test_calibrate_learns_how_far_a_step_moves_the_picture(self) -> None:
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain()
        self.assertTrue(self.viewer.status.get().startswith("Range measured"))
        # 480 world px fill 96 thumbnail px: 0.2 px per step. A step
        # right moves the picture left; a step up moves it down.
        kx, ky = self.viewer._view_scale
        self.assertAlmostEqual(kx, -0.2, delta=0.04)
        self.assertAlmostEqual(ky, 0.2, delta=0.06)
        self.assertEqual(
            json.loads(self.file.read_text(encoding="utf-8"))["view_scale"],
            [round(kx, 4), round(ky, 4)],
        )
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertIn("view scale", log)

    def test_a_flat_picture_keeps_the_share_verdict(self) -> None:
        import random

        rng = random.Random(3)
        # Each byte to 120..135, evenly: random bytes through a table, so a
        # frame costs a millisecond, not the 0.1 s of a Python loop.
        levels = bytes(120 + level % 16 for level in range(256))

        def noise() -> tuple[bytes, int, int]:
            # IR at night on a plain wall: nothing to match.
            return rng.randbytes(320 * 180 * 3).translate(levels), 320, 180

        self.camera.frame = noise
        self.viewer._last_frame = noise()
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain()
        self._calibrated_right()
        self.assertLessEqual(abs(self.viewer._aim.far[0] - 700), 20)

    def test_one_wrong_match_moves_the_range_less_than_a_step(self) -> None:
        from mipc_local.app import Viewer

        self.assertAlmostEqual(Viewer._sweep_scale([-8, -8, 40, -8, -8, -3], 40), -0.2)
        self.assertIsNone(Viewer._sweep_scale([], 40))

    def test_a_shift_at_the_search_edge_gives_no_scale(self) -> None:
        from mipc_local.app import Viewer
        from mipc_local.vision import MAX_DX

        # A sweep step wider than the search reads as its edge: 40 px
        # for 40 steps, a scale of 1.0 that is really about 1.27 (#171).
        self.assertIsNone(Viewer._sweep_scale([40, 40, 40, 40, 9], 40, 38))
        self.assertAlmostEqual(
            Viewer._sweep_scale([51, 51, 52, 51, 9], 40, MAX_DX), 51 / 40
        )
        # A calibration step of the owner's camera fits the search now.
        self.assertGreater(MAX_DX, 52)

    def _stored_at_200(self, stored_x: int) -> None:
        """Position 1's view at (200, 60), stored at stored_x, then Find
        corner: the stops confirm where the camera points."""
        from mipc_local.config import save_config

        self.viewer._view_scale = (-0.2, 0.2)
        self.corner()
        for _ in range(10):
            self.viewer.nudge(20, 0)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.store_position(1)
        self.assertEqual(self.camera.at, (200, 60))
        self.viewer._spots[1] = (stored_x, 60)
        save_config(self.file, "", "", spots=self.viewer._spots)
        self.corner()

    def _go(self) -> str:
        self.viewer.go_position(1)
        self.drain()
        return self.viewer.status.get()

    def test_a_correction_seen_twice_is_kept_for_the_next_go(self) -> None:
        self._stored_at_200(160)
        # Once is not enough: a dropped step also needs one correction.
        status = self._go()
        self.assertIn("matched to the stored view", status)
        self.assertNotIn("kept", status)
        self.assertEqual(self.viewer._spots[1], (160, 60))
        # A corrected match confirms nothing: the stops confirm again.
        self.assertIsNone(self.viewer._verified_at)
        self.corner()
        self.assertIn("next Go lands there in one move", self._go())
        kept = self.viewer._spots[1]
        self.assertLessEqual(abs(kept[0] - 200), 5)
        saved = json.loads(self.file.read_text(encoding="utf-8"))["positions"]
        self.assertEqual(tuple(saved["1"]), kept)
        self.assertNotEqual(kept, (160, 60))
        self.assertEqual(self.viewer._pending_keep, {})
        # The next Go is the counted way out, with nothing to correct, and
        # a match without correction confirms the count.
        self.corner()
        before = self.nudges()
        self.assertEqual(self._go(), "At position 1")
        self.assertEqual(self.camera.at, (200, 60))
        self.assertEqual(sum(call[1] for call in self.camera.calls[before:]), 200)
        self.assertEqual(self.viewer._verified_at, self.viewer._aim.at)

    def test_a_count_that_is_off_is_never_kept(self) -> None:
        self._stored_at_200(200)
        # The camera turns 30 steps the app did not send: every Go now
        # needs the same correction, but the position is right.
        self.camera.at = (self.camera.at[0] + 30, self.camera.at[1])
        for _ in range(3):
            self.assertIn("matched to the stored view", self._go())
            self.viewer.nudge(-100, 0)
        self.assertEqual(self.viewer._spots[1], (200, 60))

    def test_no_keep_from_an_unconfirmed_place_or_with_track_on(self) -> None:
        self._stored_at_200(160)
        self.viewer.nudge(20, 0)
        self._go()
        self.assertEqual(self.viewer._pending_keep, {})
        self.corner()
        self.viewer.motion_track.set(True)
        self._go()
        self.assertEqual(self.viewer._spots[1], (160, 60))
        self.assertEqual(self.viewer._pending_keep, {})

    def test_two_different_corrections_are_not_kept(self) -> None:
        from mipc_local.config import save_config

        self._stored_at_200(160)
        self._go()
        self.assertEqual(self.viewer._pending_keep, {1: (40, 0)})
        # Stored further off now: the next correction is 60, not 40.
        self.viewer._spots[1] = (140, 60)
        save_config(self.file, "", "", spots=self.viewer._spots)
        self.corner()
        self.assertNotIn("kept", self._go())
        self.assertEqual(self.viewer._spots[1], (140, 60))
        self.assertEqual(self.viewer._pending_keep, {1: (60, 0)})

    def test_an_unconfirmed_go_forgets_the_last_correction(self) -> None:
        self._stored_at_200(160)
        self._go()
        self.assertEqual(self.viewer._pending_keep, {1: (40, 0)})
        self.viewer.nudge(-20, 0)
        self._go()
        self.assertEqual(self.viewer._pending_keep, {})
        # So the next confirmed Go is a first correction again.
        self.corner()
        self.assertNotIn("kept", self._go())
        self.assertEqual(self.viewer._spots[1], (160, 60))

    def test_a_keep_that_cannot_be_saved_keeps_the_old_position(self) -> None:
        self._stored_at_200(160)
        self._go()
        self.corner()
        with mock.patch("mipc_local.app.save_config", side_effect=OSError("disk full")):
            self.assertIn("Not kept", self._go())
        self.assertEqual(self.viewer._spots[1], (160, 60))

    def test_a_calibration_sweep_step_is_measured_not_capped(self) -> None:
        from mipc_local.vision import measure_shift, thumb

        # 255 world steps are 51 thumbnail pixels: the owner's 40-step
        # sweep. The old search read that as its edge, 40 (#171).
        self.camera.at = (100, 60)
        before = thumb(*self.camera.frame())
        self.camera.at = (355, 60)
        after = thumb(*self.camera.frame())
        dx, _dy, cost, still = measure_shift(before, after)
        self.assertLessEqual(abs(abs(dx) - 51), 1)
        self.assertLess(cost, 0.7 * still)

    def test_a_near_match_after_a_correction_is_a_match(self) -> None:
        from mipc_local.app import MATCH_NEAR_PX

        route = {"snap": object(), "tries": 1, "fine_error": 9}
        self.viewer._view_scale = (-0.2, 0.2)
        with mock.patch.object(
            self.viewer, "_shift_from", return_value=(MATCH_NEAR_PX, 0, 31.5, 43.4)
        ):
            self.assertIsNone(self.viewer._fine_step(route))
        self.assertTrue(route.get("matched"))
        # Before any correction, the same reading is not trusted.
        route = {"snap": object(), "tries": 0}
        with mock.patch.object(
            self.viewer, "_shift_from", return_value=(MATCH_NEAR_PX, 0, 31.5, 43.4)
        ):
            self.assertIsNone(self.viewer._fine_step(route))
        self.assertFalse(route.get("matched"))

    def test_fine_stops_when_it_does_not_get_closer(self) -> None:
        # A scale with the wrong sign: each move makes the view worse.
        self.viewer._view_scale = (0.2, -0.2)
        self.viewer.find_corner()
        self.drain()
        for _ in range(10):
            self.viewer.nudge(20, 0)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.store_position(1)
        self.camera.gain = 0.85
        self.viewer.go_position(1)
        self.drain()
        self.assertNotIn("matched", self.viewer.status.get())
        # At most one wrong move of half a step, then it stopped.
        self.assertLessEqual(abs(self.camera.at[0] - 170), 75 + 5)

    def test_no_stored_view_means_no_fine_tune(self) -> None:
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._spots = {2: (100, 40)}
        self.viewer.go_position(2)
        self.drain()
        self.assertEqual(self.viewer.status.get(), "At position 2")
        self.assertEqual(self.camera.at, (100, 40))

    def test_calibrate_needs_the_picture(self) -> None:
        self.viewer._frame_at = -100.0
        self.live = False
        self.viewer.measure_range()
        self.assertIn("Tick Watch first", self.viewer.status.get())
        self.assertEqual(self.camera.calls, [])
        # Calibrate needs no picture: one move into the stops (#209).
        self.viewer.calibrate()
        self.drain()
        self.assertTrue(self.viewer.status.get().startswith("Calibrated"), self.viewer.status.get())
        self.assertEqual(self.viewer._aim.at, self.camera.at)

    def test_calibrate_without_any_stop_gives_up(self) -> None:
        from mipc_local.aim import CAL_MAX_STEPS

        self.camera.far = (100_000, 200)
        # Past the edge of the test room the picture would end: judge
        # this endless pan by the share alone.
        self.camera.frame = None
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain(limit=3000)
        self.assertIn("no stop found", self.viewer.status.get())
        self.assertIsNone(self.viewer._aim.far)
        right = [c for c in self.camera.calls if c[1:] == (40, 0)]
        self.assertEqual(len(right), CAL_MAX_STEPS)

    def corner(self) -> None:
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.find_corner()
        self.drain()

    def test_long_go_moves_teach_the_pan_speed(self, reply: float = 0.0) -> None:
        # Measure range's sweep gave 43 steps/s; the camera turns 62, under
        # the cap, timed stop to stop (#220, #280). ``reply``: the camera
        # answers that late, turning meanwhile (#281 review).
        case = self

        class Answer(Camera):
            def nudge(self, x: int, y: int) -> None:
                super().nudge(x, y)
                sent = case.clock
                if reply:
                    # The stream keeps coming while the answer is out.
                    case._stream_to(sent)
                    case.drain(limit=sent + reply)
                    case.clock = self.clock = max(case.clock, sent + reply)
                    case._stream_to(case.clock)

        self.camera = Answer(at=(300, 100), far=(700, 200), speed=62.0)
        self.viewer.session = self.camera
        # On this thread: the send runs the window's timers, frames too.
        self.viewer._camera_call = lambda fn: fn()
        self.viewer._aim.far = (700, None)
        self.viewer._aim.at = (300, 100)
        self.viewer._speed = (43.15, 28.62)
        # The stream shows a turn about a quarter second after the send.
        self.camera.lag = 0.25
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._spots = {1: (50, 100), 2: (300, 100)}
        took = []
        for slot in (1, 2, 1, 2):
            self.viewer._frame_at = self.clock
            self.viewer._last_frame = self.camera.frame()
            started = self.clock
            self.viewer.go_position(slot)
            self.drain(until=lambda: self.viewer._route is None)
            took.append(self.clock - started)
        # Learned after three moves: the camera's own, within 6 %.
        self.assertAlmostEqual(self.viewer._speed[0], 62.0, delta=0.06 * 62.0)
        self.assertEqual(self.viewer._speed[1], 28.62)
        saved = json.loads(self.file.read_text(encoding="utf-8"))["motor_speed"]
        self.assertEqual(saved[0], self.viewer._speed[0])
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("pan speed "), 1)
        # The fourth Go, timed at the learned speed, ends sooner.
        self.assertLess(took[3], took[1] - 0.4)

    def test_a_late_answer_still_times_the_move(self) -> None:
        # The turn shows about 0.18 s after the send, and an answer can
        # take 0.65 to 2 s: the timer starts before the send, or it sees
        # the turn already going and times nothing (#281 review).
        self.test_long_go_moves_teach_the_pan_speed(reply=0.8)

    def test_calibrate_with_the_picture_sets_the_pan_speed(self) -> None:
        # The move to the middle, timed from the frames, sets the speed at
        # once: what calibrating is for (#280).
        self.camera = Camera(at=(420, 100), far=(700, 200), speed=62.0)
        self.camera.lag = 0.25
        self.viewer.session = self.camera
        self.viewer._aim.far = (700, None)
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._speed = (55.3, 28.62)
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer.calibrate()
        self.drain(until=lambda: self.viewer._route is None)
        self.assertTrue(self.viewer.status.get().startswith("Calibrated"), self.viewer.status.get())
        self.assertAlmostEqual(self.viewer._speed[0], 62.0, delta=0.06 * 62.0)
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertIn("pan speed ", log)

    def test_a_late_piece_does_not_speed_the_middle_up(self) -> None:
        # The middle goes in pieces; one answered 2 s late stops the
        # camera a moment mid-move. That pause is part of the move's time:
        # ended there, the middle stored 66.5 to 70 for a camera at 62
        # (#281 re-review).
        self._pieces_on()
        case = self
        calls = []

        class Late(Camera):
            def nudge(self, x: int, y: int) -> None:
                super().nudge(x, y)
                calls.append((x, y))
                if x > 0 and len([c for c in calls if c[0] > 0]) == 6:
                    sent = case.clock
                    case._stream_to(sent)
                    case.drain(limit=sent + 2.0)
                    case.clock = self.clock = max(case.clock, sent + 2.0)
                    case._stream_to(case.clock)

        self.camera = Late(at=(420, 100), far=(700, 200), speed=62.0)
        self.camera.lag = 0.25
        self.viewer.session = self.camera
        self.viewer._camera_call = lambda fn: fn()
        self.viewer._aim.far = (700, None)
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._speed = (55.3, 28.62)
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer.calibrate()
        self.drain(until=lambda: self.viewer._route is None)
        self.assertTrue(self.viewer.status.get().startswith("Calibrated"), self.viewer.status.get())
        # Never faster than the camera: the waits would come up short.
        self.assertLessEqual(self.viewer._speed[0], 62.0 * 1.03)

    def test_long_go_moves_in_pieces_teach_the_pan_speed(self) -> None:
        # The picture of a move sent in pieces is one move's (#231).
        self._pieces_on()
        self.test_long_go_moves_teach_the_pan_speed()

    def test_a_long_move_goes_out_in_pieces_without_a_break(self) -> None:
        # The camera has no stop, so a long move goes out in short pieces
        # that Stop can end; the camera never waits between them (#231).
        self._pieces_on()
        sends = self._line_camera()
        self.viewer._spots = {1: (400, 100)}
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is None)
        self.assertEqual(self.camera.at, (400, 100))
        steps = [send[2] for send in sends]
        self.assertGreater(len(steps), 5)
        self.assertEqual((sum(x for x, _ in steps), sum(y for _, y in steps)), (300, 0))
        self.assertTrue(all(abs(x) <= FEED_PIECE_S * FEED_SPEED[0] + 1 for x, _ in steps))
        # Every piece after the first goes out while the one before turns.
        self.assertTrue(all(at < busy for at, busy, _ in sends[1:]))
        self.assertEqual(self.viewer.status.get(), "At position 1")

    def test_stop_ends_a_long_move_within_half_a_second(self) -> None:
        # Find corner's move into the stops runs about 20 s (#231). With
        # the owner's range it is a steep line (#232 review).
        self._pieces_on()
        self._line_camera(far=(465, 200))
        self.viewer.find_corner()
        self.drain(until=lambda: self.clock >= 2.0)
        sent = len(self.camera.calls)
        stopped = self.clock
        self.viewer.stop_route()
        self.drain()
        self.assertEqual(len(self.camera.calls), sent)
        # The camera turns only what it has: half a second at most.
        left = self.camera.busy_until - stopped
        self.assertLessEqual(left, FEED_PIECE_S + FEED_AHEAD_S + 0.1)
        # The window counts it busy that long, never less.
        self.assertGreaterEqual(self.viewer._free_at, self.camera.busy_until)
        self.assertLess(self.viewer._free_at - stopped, 1.0)
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertRegex(log, r"cancelled unsent=\(-\d+, -\d+\)")

    def test_stop_while_a_piece_goes_out_counts_that_piece(self) -> None:
        # Stop clicked while a piece's request is out: the camera turns
        # it, so the window counts it busy for it (#232 review). A flat
        # line: the fake turns each of its pieces at the line's speed.
        self._pieces_on()
        self._line_camera()
        real = self.viewer._camera_call
        sent: list[bool] = []

        def call(fn: Callable[[], object]) -> object:
            value = real(fn)
            sent.append(True)
            if len(sent) == 4:
                self.viewer.stop_route()
            return value

        self.viewer._camera_call = call
        self.viewer.find_corner()
        self.drain()
        self.assertEqual(len(self.camera.calls), 4)
        self.assertGreaterEqual(self.viewer._free_at, self.camera.busy_until)

    def test_a_step_is_judged_once_all_its_pieces_are_out(self) -> None:
        # A tilt speed learned too high times the move into the stops
        # shorter than its pieces take: the next phase still waits for the
        # last piece, and every piece goes out (#232 review).
        self._pieces_on()
        self._line_camera(far=(465, 200))
        self.viewer._speed = (70.0, 60.0)
        self.viewer.find_corner()
        self.drain()
        tilts = [call[2] for call in self.camera.calls]
        downs = [i for i, y in enumerate(tilts) if y < 0]
        ups = [i for i, y in enumerate(tilts) if y > 0]
        self.assertEqual(sum(y for y in tilts if y < 0), -220)
        self.assertTrue(ups)
        self.assertLess(max(downs), min(ups))

    def test_a_press_ends_a_long_move_and_waits_only_for_what_was_sent(self) -> None:
        self._pieces_on()
        sends = self._line_camera()
        self.viewer._spots = {1: (600, 100)}
        self.viewer.go_position(1)
        self.drain(until=lambda: self.clock >= 1.0)
        pressed = self.clock
        self.viewer.nudge(-10, 0)
        self.drain()
        self.assertEqual(self.camera.calls[-1], ("nudge", -10, 0))
        # No more of the Go went out: the press follows what was sent.
        self.assertLess(sends[-1][0] - pressed, FEED_PIECE_S + FEED_AHEAD_S)
        self.assertLess(sum(call[1] for call in self.camera.calls[:-1]), 200)
        self.assertIsNone(self.viewer._route)

    def test_stop_after_a_tilt_press_leaves_half_a_second(self) -> None:
        # A tilt press, counted at Measure range's speed, still turning when
        # a long Go starts. Its pieces are paced from when the camera may be
        # free at the fastest, not from the count's wait cut by the pan's
        # ratio, which sent them a second early (#234).
        self._pieces_on()
        self._line_camera()
        self.viewer._speed = (43.15, 28.62)
        self.viewer.nudge(0, 40)
        self.viewer._spots = {1: (250, 140)}
        self.viewer.go_position(1)
        self.drain(until=lambda: self.clock >= 2.0)
        stopped = self.clock
        self.viewer.stop_route()
        self.drain()
        self.assertLessEqual(self.camera.busy_until - stopped, FEED_PIECE_S + FEED_AHEAD_S + 0.1)
        self.assertGreaterEqual(self.viewer._free_at, self.camera.busy_until)

    def test_stop_on_a_line_near_one_in_three_leaves_half_a_second(self) -> None:
        # A line just flatter than 1 in 3 once cut into pieces of which
        # half were steeper, which the camera turns at the tilt's speed:
        # Stop left 0.9 s and the count ended a second early (#234). Its
        # pieces are all flat now (#239 review).
        self._pieces_on()
        self._line_camera()
        self.viewer._spots = {1: (220, 139)}
        self.viewer.go_position(1)
        # The move takes 1.7 s: Stop part way.
        self.drain(until=lambda: self.clock >= 1.0)
        stopped = self.clock
        self.viewer.stop_route()
        self.drain()
        self.assertLessEqual(self.camera.busy_until - stopped, FEED_PIECE_S + FEED_AHEAD_S + 0.1)
        self.assertGreaterEqual(self.viewer._free_at, self.camera.busy_until)

    def test_a_long_move_is_never_counted_free_before_the_camera(self) -> None:
        # The same line, run to the end: when its last piece goes out, the
        # count's end is not before the camera's (#234).
        self._pieces_on()
        sends = self._line_camera()
        self.viewer._spots = {1: (220, 139)}
        self.viewer.go_position(1)
        last = len(sends)
        free = []
        while self.queue and self.viewer._route is not None:
            self.drain(until=lambda: len(sends) > last or self.viewer._route is None)
            last = len(sends)
            free.append(self.viewer._free_at - self.camera.busy_until)
        self.assertEqual(self.camera.at, (220, 139))
        self.assertGreaterEqual(min(free), -0.01)

    def test_a_piece_out_while_its_step_settles_feeds_only_the_next_step(self) -> None:
        # The last piece of a step goes out while that step settles and the
        # next step starts its own pieces: only the next step's feed sends
        # them, not a second one left from the piece (#232 review, #234).
        # Find corner: the move into the stops, then the raise, both long.
        self._pieces_on()
        sends = self._line_camera(far=(465, 200))
        real = self.viewer._camera_call
        seen = {"done": False}

        def call(fn):
            route = self.viewer._route
            last = route is not None and route.get("feed") == []
            value = real(fn)
            if last and not seen["done"]:
                seen["done"] = True
                step = route["step"]
                self.drain(
                    until=lambda: self.viewer._route is None
                    or (self.viewer._route["step"] != step and self.viewer._route.get("feed"))
                )
            return value

        self.viewer._camera_call = call
        self.viewer.find_corner()
        self.drain()
        self.assertTrue(seen["done"])
        self.assertIsNone(self.viewer._route)
        self.assertEqual(self.camera.at[0], 0)
        # One feed sends one piece at a time: a second would send them in
        # pairs, at the same moment.
        times = [at for at, _busy, _ in sends]
        self.assertGreater(min(b - a for a, b in zip(times, times[1:])), 0.01)

    def test_arrows_that_cancel_out_during_a_go_stop_it(self) -> None:
        # An arrow cuts a Go and waits for the camera; the arrow back,
        # clicked at once, cancels it, so nothing goes out and nothing ends
        # the Go. It must not then say it arrived with the whole move
        # counted (#241 review).
        self._pieces_on()
        self._line_camera()
        self.viewer._speed = (43.15, 28.62)
        real = self.viewer._camera_call

        def call(fn: Callable[[], object]) -> object:
            value = real(fn)
            if len(self.camera.calls) == 4:
                self.viewer.nudge(20, 0)
                self.viewer.root.after(50, lambda: self.viewer.nudge(-20, 0))
            return value

        self.viewer._camera_call = call
        self.viewer._spots = {1: (600, 100)}
        self.viewer.go_position(1)
        self.drain()
        self.assertIsNone(self.viewer._route)
        self.assertNotEqual(self.camera.at, (600, 100))
        self.assertIsNone(self.viewer._aim.at)
        self.assertTrue(self.viewer.status.get().startswith("Stopped"))

    def test_a_flat_line_goes_out_in_flat_pieces(self) -> None:
        # A line just flatter than 1 in 3 is cut so that no piece is
        # steeper than 1 in 3: the camera turns each at the pan's speed,
        # and the whole move takes as long as it would sent whole (#239
        # review).
        self._flat_pieces((220, 139), (120, 39))

    def test_a_line_of_exactly_one_in_three_goes_out_in_flat_pieces(self) -> None:
        # 1 in 3 itself is flat: none of its pieces may round steep.
        self._flat_pieces((220, 140), (120, 40))

    def _flat_pieces(self, target: tuple[int, int], move: tuple[int, int]) -> None:
        self._pieces_on()
        sends = self._line_camera()
        self.viewer._spots = {1: target}
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is None)
        pieces = [send[2] for send in sends[:6]]
        self.assertEqual((sum(x for x, _ in pieces), sum(y for _, y in pieces)), move)
        self.assertTrue(all(abs(y) * 3 <= abs(x) for x, y in pieces))
        self.assertTrue(all(at < busy for at, busy, _ in sends[1:6]))

    def test_stop_while_the_first_piece_goes_out_counts_it(self) -> None:
        # Stop clicked while the first piece's request is out: the camera
        # turns it, so the window counts it busy for it (#239 review).
        self._pieces_on()
        self._line_camera()
        real = self.viewer._camera_call

        def call(fn: Callable[[], object]) -> object:
            value = real(fn)
            if len(self.camera.calls) == 1:
                self.viewer.stop_route()
            return value

        self.viewer._camera_call = call
        self.viewer._spots = {1: (400, 100)}
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(len(self.camera.calls), 1)
        # That piece, not the whole move.
        busy = self.camera.busy_until
        self.assertTrue(busy <= self.viewer._free_at <= busy + 0.1)
        self.assertTrue(busy - 0.05 <= self.viewer._free_fast <= busy + 0.05)

    def test_an_arrow_during_the_first_piece_sends_no_more_of_the_go(self) -> None:
        # At Measure range's speed the first piece counts long enough that
        # an arrow clicked while it goes out waits: the Go sends nothing
        # more, and the arrow goes out next (#239 re-review).
        self._pieces_on()
        self._line_camera()
        self.viewer._speed = (43.15, 28.62)
        real = self.viewer._camera_call

        def call(fn: Callable[[], object]) -> object:
            value = real(fn)
            if len(self.camera.calls) == 1:
                self.viewer.nudge(-10, 0)
            return value

        self.viewer._camera_call = call
        self.viewer._spots = {1: (400, 100)}
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(len(self.camera.calls), 2)
        self.assertEqual(self.camera.calls[-1], ("nudge", -10, 0))

    def _go_without_a_break(self, before: Callable[[], None]) -> None:
        # From cef0b5f's review (#239): whatever went before, a Go's
        # pieces go out while the camera still turns the last.
        self._pieces_on()
        sends = self._line_camera()
        self.viewer._speed = (43.15, 28.62)
        before()
        first = len(sends)
        self.viewer._spots = {1: (600, self.camera.at[1])}
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is None)
        later = sends[first:]
        self.assertGreater(len(later), 3)
        self.assertTrue(all(at < busy for at, busy, _ in later[1:]))

    def test_a_go_after_a_pan_press_goes_on_without_a_break(self) -> None:
        self._go_without_a_break(lambda: self.viewer.nudge(80, 0))

    def test_a_go_after_two_quick_presses_goes_on_without_a_break(self) -> None:
        def presses() -> None:
            self.viewer.nudge(80, 0)
            self.viewer.nudge(80, 0)
            self.drain(until=lambda: len(self.camera.calls) >= 2)

        self._go_without_a_break(presses)

    def test_a_go_after_stop_at_measure_range_speed_goes_on_without_a_break(self) -> None:
        def go_and_stop() -> None:
            self.viewer._spots = {1: (650, 100)}
            self.viewer.go_position(1)
            self.drain(until=lambda: self.clock >= 1.0)
            self.viewer.stop_route()
            self.viewer._aim.at = self.camera.at

        self._go_without_a_break(go_and_stop)

    def test_a_go_after_stop_is_paced_from_what_was_sent(self) -> None:
        # Stop leaves the camera only what was sent: the next Go's pieces
        # go out without a break, not paced behind the pieces never sent
        # (#234).
        self._pieces_on()
        sends = self._line_camera()
        self.viewer._spots = {1: (600, 100), 2: (100, 100)}
        self.viewer.go_position(1)
        self.drain(until=lambda: self.clock >= 1.0)
        self.viewer.stop_route()
        first = len(sends)
        self.viewer.go_position(2)
        pieces = 1 + len(self.viewer._route.get("feed") or [])
        self.drain(until=lambda: self.viewer._route is None)
        later = sends[first : first + pieces]
        self.assertGreater(len(later), 3)
        self.assertTrue(all(at < busy for at, busy, _ in later[1:]))

    def _judged_once_all_pieces_are_out(self, live: bool) -> None:
        # A tilt speed learned too high ends a step's wait before its last
        # piece goes out: the step is judged only once every piece is out
        # (#232 review, #234). The waits are cut short here, and the
        # picture never shows motion, so that the pieces outlast them.
        self._pieces_on()
        self._line_camera()
        self.viewer._speed = (70.0, 120.0)
        self.live = live
        if not live:
            self.viewer._frame_at = -100.0
        self.camera.motion = lambda: 0
        left: list[object] = []
        real = self.viewer._settled

        def settled(gen, moved, judged=True):
            route = self.viewer._route
            left.append(route.get("feed") if route is not None else None)
            return real(gen, moved, judged)

        self.viewer._settled = settled
        with mock.patch.multiple(
            app_module, BLIND_WAIT_S=0.1, SETTLE_MIN_S=0.1, SEEN_MIN_S=0.1
        ), mock.patch.object(self.viewer, "_step_wait", lambda _step: 0.1):
            self.viewer._spots = {1: (100, 190)}
            self.viewer.go_position(1)
            self.drain(limit=20.0, until=lambda: self.viewer._route is None)
        # Judged at least once, and never with pieces still to send.
        self.assertTrue(left)
        self.assertFalse(any(left))

    def test_a_step_without_the_picture_is_judged_once_all_its_pieces_are_out(self) -> None:
        self._judged_once_all_pieces_are_out(live=False)

    def test_a_step_with_the_picture_is_judged_once_all_its_pieces_are_out(self) -> None:
        self._judged_once_all_pieces_are_out(live=True)

    def test_short_steep_or_odd_moves_teach_nothing(self) -> None:
        self.viewer._speed = (43.15, 28.62)
        for step, turned in (
            ((60, 0), 1.5),             # too short to tell
            ((120, 60), 3.0),           # steep: the tilt's speed
            ((255, 0), 0.5),            # 510 steps/s: not a real time
            ((255, 0), None),           # the picture did not show it well
        ):
            self.viewer._learn_pan_speed({"step": step, "turned": turned})
        self.assertEqual(self.viewer._pan_seen, [])
        # Two good ones are not enough; the third sets the median.
        for turned in (3.5, 4.0):
            self.viewer._learn_pan_speed({"step": (255, 0), "turned": turned})
        self.assertEqual(self.viewer._speed, (43.15, 28.62))
        self.viewer._learn_pan_speed({"step": (-255, 5), "turned": 3.6})
        # The median, 255 / 3.6 = 70.8, stops at the cap (#221 review).
        self.assertEqual(self.viewer._speed[0], 70.0)
        # Within 5 % of it: nothing to save.
        before = self.viewer._speed
        self.viewer._learn_pan_speed({"step": (255, 0), "turned": 3.7})
        self.assertEqual(self.viewer._speed, before)

    def test_each_frame_of_a_move_goes_to_its_timer(self) -> None:
        # The stream's own frames time a move stop to stop (#280).
        fed = []

        class Spy:
            def feed(self, picture, now):
                fed.append(now)

        self.viewer._route = {"turn": Spy()}
        try:
            self.viewer._show_rgb(*self.camera.frame())
            self.viewer._show_rgb(*self.camera.frame())
        finally:
            self.viewer._route = None
        self.assertEqual(len(fed), 2)

    def test_the_move_to_the_middle_sets_the_pan_speed_at_once(self) -> None:
        # Calibrate's own move from the stops, timed stop to stop, is what
        # calibrating is for: one sets the speed, past any three Go moves
        # (#280).
        self.viewer._speed = (55.3, 28.62)
        for _ in range(3):
            self.viewer._learn_pan_speed({"step": (255, 0), "turned": 255 / 56.0})
        self.viewer._learn_pan_speed({"step": (232, 0), "turned": 232 / 64.0, "item": "middle"})
        self.assertAlmostEqual(self.viewer._speed[0], 64.0, delta=0.1)
        self.assertEqual(self.viewer._pan_seen, [232 / (232 / 64.0)])
        # A middle that turned back first took up 2 steps of play the
        # picture did not show: those are not part of its time.
        self.viewer._learn_pan_speed({"step": (232, 0), "turned": 230 / 60.0, "item": "middle", "play": 2})
        self.assertAlmostEqual(self.viewer._speed[0], 60.0, delta=0.1)
        self.viewer._learn_pan_speed({"step": (232, 0), "turned": 232 / 64.0, "item": "middle"})
        # A middle the picture did not time keeps the speed, and says so.
        self.viewer._learn_pan_speed({"step": (232, 0), "turned": None, "item": "middle"})
        self.assertAlmostEqual(self.viewer._speed[0], 64.0, delta=0.1)
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertIn("pan speed kept at 64.0", log)
        # So does one that read no real speed.
        self.viewer._learn_pan_speed({"step": (232, 0), "turned": 232 / 10.0, "item": "middle"})
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertIn("pan speed kept at 64.0: the middle read 10.0 steps/s", log)

    def test_the_learned_pan_speed_is_the_median(self) -> None:
        self.viewer._speed = (43.15, 28.62)
        for seen in (50.0, 66.0, 60.0):
            self.viewer._learn_pan_speed({"step": (255, 0), "turned": 255 / seen})
        self.assertAlmostEqual(self.viewer._speed[0], 60.0, delta=0.1)

    def test_a_step_past_the_search_never_ends_early_on_a_match(self) -> None:
        # 300 steps are 60 thumbnail px: past the 52 the search trusts, so
        # a match there is between two views that do not overlap (#221).
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        before = self.viewer._live_thumb()
        self.camera.at = (self.camera.at[0] + 40, self.camera.at[1])
        self.viewer._last_frame = self.camera.frame()
        self.assertTrue(self.viewer._shows_step({"before": before, "step": (40, 0)}))
        self.assertFalse(self.viewer._shows_step({"before": before, "step": (300, 0)}))
        # Tilt: 15 steps show; 120 steps are 24 px, past the 20 the search
        # trusts, so even a real tilt shift does not count.
        self.viewer._last_frame = self.camera.frame()
        before = self.viewer._live_thumb()
        self.camera.at = (self.camera.at[0], self.camera.at[1] + 15)
        self.viewer._last_frame = self.camera.frame()
        self.assertTrue(self.viewer._shows_step({"before": before, "step": (0, 15)}))
        self.assertFalse(self.viewer._shows_step({"before": before, "step": (0, 120)}))

    def test_a_move_with_no_picture_waits_the_motor_alone(self) -> None:
        # No picture to wait for: the lag is not added (#221 re-review).
        self.viewer._aim.far = (700, None)
        self.viewer._aim.at = (300, 100)
        self.camera.at = (300, 100)
        # At the cap, where the least wait with a picture adds the lag.
        self.viewer._speed = (70.0, 28.62)
        self.viewer._spots = {1: (50, 100)}
        self.live = False
        self.viewer._frame_at = -100.0
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is None)
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        took = float(re.search(r"settled moved=True .*took=([0-9.]+)s", log).group(1))
        self.assertLess(took, 250 / 70 + 0.5 + 0.3)

    def test_a_learned_pan_speed_never_passes_the_cap(self) -> None:
        from mipc_local.app import PAN_MOST

        # One long move can read up to 89 steps/s; the camera turns 71-75
        # (#221 review). Three at 85 stop at the cap.
        self.viewer._speed = (43.15, 28.62)
        for _ in range(3):
            self.viewer._learn_pan_speed({"step": (255, 0), "turned": 255 / 85})
        self.assertEqual(self.viewer._speed[0], PAN_MOST)
        # Over 90 is not a speed at all.
        self.viewer._pan_seen = []
        self.viewer._learn_pan_speed({"step": (255, 0), "turned": 255 / 95})
        self.assertEqual(self.viewer._pan_seen, [])

    def test_calibrate_counts_from_the_stops_without_the_picture(self) -> None:
        # The owner's measured values stay; only the count starts over (#209).
        self.camera = Camera(at=(420, 100), speed=40.0)
        self.viewer.session = self.camera
        self.live = False
        self.viewer._frame_at = -100.0
        self.viewer._aim.far = (700, None)
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._speed = (40.0, 25.0)
        self.viewer._spots = {1: (100, 30), 2: (600, 45)}
        save_config(self.file, "", "", far=(700, None), scale=(-0.2, 0.2), speed=(40.0, 25.0))
        before = json.loads(self.file.read_text(encoding="utf-8"))
        self.viewer._aim.at = (420, 100)
        self.viewer.calibrate()
        # Until the stops are reached, where it points is not known.
        self.assertIsNone(self.viewer._aim.at)
        self.assertTrue(self.viewer.position_text.get().startswith("Pan ?"))
        self.drain(limit=5000)
        self.assertEqual(self.camera.calls[0], ("nudge", -760, -220))
        self.assertEqual(self.camera.queued, 0)
        self.assertEqual(self.camera.at, (350, 45))
        # To the middle in one move, not halves that each settle (#280).
        self.assertEqual([call for call in self.camera.calls if call[1] > 0], [("nudge", 350, 0)])
        self.assertEqual(self.viewer._aim.at, (350, 45))
        self.assertTrue(
            self.viewer.status.get().startswith("Calibrated from the bottom left stops"),
            self.viewer.status.get(),
        )
        self.assertIn("At the middle of pan 0 to 700", self.viewer.status.get())
        after = json.loads(self.file.read_text(encoding="utf-8"))
        for key in ("pan_range", "view_scale", "motor_speed"):
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(self.viewer._view_scale, (-0.2, 0.2))
        self.assertEqual(self.viewer._speed, (40.0, 25.0))

    def _owner_camera(self, lag: float) -> None:
        self.camera = LineCamera(at=(372, 34), far=(465, 400), lag=lag)
        self.camera.clock = self.clock
        self.viewer.session = self.camera
        self.viewer._aim.far = (465, None)
        self.viewer._speed = (43.15, 28.62)
        self.viewer._view_scale = (-1.225, 1.2)
        self.viewer._spots = {1: (117, 39), 2: (227, 34), 3: (372, 34)}
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock

    def test_a_move_is_timed_along_its_line(self) -> None:
        # The owner's footage: (350, 5) at the pan's speed, (60, 27) and
        # the home move at the tilt's speed along their length (#210 review).
        import math

        self.viewer._speed = (43.15, 28.62)
        seconds = self.viewer._motor_seconds
        self.assertAlmostEqual(seconds((350, 5)), math.hypot(350, 5) / 43.15)
        self.assertAlmostEqual(seconds((60, 27)), math.hypot(60, 27) / 28.62)
        self.assertAlmostEqual(seconds((-525, -220)), math.hypot(525, 220) / 28.62)
        self.assertAlmostEqual(seconds((0, 10)), 10 / 28.62)
        self.assertAlmostEqual(seconds((-40, 0)), 40 / 43.15)
        self.viewer._speed = None
        self.assertIsNone(seconds((10, 10)))

    def test_find_corner_waits_out_the_owners_home_move(self) -> None:
        # The home move runs about 18.5 s on the owner's camera; the
        # picture shows a step 1.1 to 1.4 s late (#210 review).
        for lag in (1.1, 1.4):
            with self.subTest(lag=lag):
                self.tearDown()
                self.setUp()
                self._owner_camera(lag)
                self.viewer.find_corner()
                self.drain()
                self.assertIn("At the corner", self.viewer.status.get())
                self.assertEqual(self.viewer._aim.at, self.camera.at)
                self.assertEqual(self.camera.queued, 0)

    def test_a_go_replaced_while_turning_waits_for_the_turn(self) -> None:
        # The camera finishes a stopped Go's move first: the new one is
        # timed from there (#210 review).
        self._owner_camera(1.2)
        start = self.clock
        self.viewer.go_position(1)
        self.drain(limit=start + 5)
        self.viewer.go_position(2)
        self.drain()
        self.assertTrue(self.viewer.status.get().startswith("At position 2"), self.viewer.status.get())
        self.assertEqual(self.viewer._aim.at, self.camera.at)
        self.assertEqual(self.camera.at, (227, 34))
        # Only the replacing move itself was sent while the camera turned:
        # nothing after it was sent before the camera was free.
        self.assertEqual(self.camera.queued, 1)

    def test_calibrate_without_a_measured_range_says_how_to_get_one(self) -> None:
        from mipc_local.aim import HOME_RAISE

        self.viewer.calibrate()
        self.drain(limit=5000)
        self.assertEqual(self.camera.at, (0, HOME_RAISE))
        self.assertIn("Measure range", self.viewer.status.get())

    def test_find_corner_is_one_move_into_the_stops(self) -> None:
        from mipc_local.aim import HOME_RAISE

        # No picture needed: the stops are mechanical (#209).
        self.live = False
        self.viewer._frame_at = -100.0
        self.viewer.find_corner()
        self.drain()
        self.assertEqual(self.camera.at, (0, HOME_RAISE))
        self.assertEqual(self.viewer._aim.at, (0, HOME_RAISE))
        self.assertIn("At the corner", self.viewer.status.get())
        self.assertEqual(self.camera.calls[0], ("nudge", -700, -220))
        # With a pan range measured, the move is that range and some, and
        # never under 700: a range measured short must not stop it short.
        for far, pan in ((700, 760), (480, 700)):
            self.camera.calls.clear()
            self.viewer._aim.far = (far, None)
            self.viewer.find_corner()
            self.drain()
            self.assertEqual(self.camera.calls[0], ("nudge", -pan, -220))
        self.assertEqual(self.camera.queued, 0)

    def test_the_move_into_the_stops_is_timed_at_the_pans_speed(self) -> None:
        # A line steeper than one tilt step in three turns at the tilt's
        # speed: (600, 220) was waited 29.4 s at the learned (70, 28.62),
        # though the camera reached the stops in 4.5 s (#244).
        self._pieces_on()
        self.viewer._speed = (70.0, 28.62)
        self.viewer.find_corner()
        route = self.viewer._route
        self.assertIsNotNone(route)
        length = (700**2 + 220**2) ** 0.5
        self.assertAlmostEqual(route["home_wait"], 1.15 * length / 70.0 + 0.5, places=3)
        # The motor runs the move out against the stops. Stored at the cap,
        # the wait still covers the slowest pan measured stop to stop, 61.2
        # steps/s, with room to spare (#281 review).
        self.assertGreater(route["home_wait"], length / 61.2 + 0.3)
        self.assertLess(route["home_wait"], 13.0)
        self.drain()
        self.assertIn("At the corner", self.viewer.status.get())
        # Every piece is flatter than one in three, never exactly that: the
        # (9, 3) pieces of the old line turned at the tilt's speed (#246
        # review).
        pieces = [call[1:] for call in self.camera.calls if call[0] == "nudge" and call[2] < 0]
        self.assertGreater(len(pieces), 1)
        self.assertEqual(tuple(map(sum, zip(*pieces))), (-700, -220))
        for x, y in pieces:
            self.assertGreater(abs(x), 3 * abs(y), (x, y))

    def test_find_corner_store_and_go_from_where_it_points(self) -> None:
        self.corner()
        for _ in range(5):
            self.viewer.nudge(20, 0)
        self.viewer.store_position(1)
        self.viewer.nudge(0, 20)
        self.viewer.store_position(2)
        self.assertEqual(self.viewer._spots, {1: (100, 60), 2: (100, 80)})
        sent = self.nudges()
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(self.camera.at, (100, 60))
        self.assertEqual(
            self.viewer.status.get(),
            "At position 1, view not matched (run Measure range (under Store) to learn the picture scale)",
        )
        # No trip to the stops: one step straight there.
        self.assertEqual(self.camera.calls[sent:], [("nudge", 0, -20)])

    def test_go_without_a_known_aim_finds_the_corner_first(self) -> None:
        self.viewer._spots = {2: (100, 40)}
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.go_position(2)
        self.drain()
        self.assertEqual(self.camera.at, (100, 40))
        self.assertEqual(self.viewer.status.get(), "At position 2")

    def test_go_without_a_known_aim_homes_without_the_picture(self) -> None:
        self.viewer._spots = {2: (100, 40)}
        self.viewer._frame_at = -100.0
        self.live = False
        self.viewer.go_position(2)
        self.drain()
        self.assertEqual(self.camera.calls[0], ("nudge", -700, -220))
        self.assertEqual(self.camera.at, (100, 40))
        self.assertIn("At position 2", self.viewer.status.get())

    def test_a_known_aim_goes_without_the_picture(self) -> None:
        self.viewer._spots = {2: (100, 40)}
        self.viewer._aim.at = (0, 60)
        self.camera.at = (0, 60)
        self.viewer._frame_at = -100.0
        self.live = False
        self.viewer.go_position(2)
        self.drain()
        self.assertEqual(self.camera.at, (100, 40))

    def test_no_command_is_sent_while_the_camera_is_busy(self) -> None:
        # A slow motor: 20 steps a second. Each step waits for the last.
        self.camera = Camera(speed=20.0)
        self.viewer.session = self.camera
        self.viewer._spots = {1: (500, 150)}
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.go_position(1)
        self.drain(limit=900)
        self.assertEqual(self.camera.at, (500, 150))
        self.assertEqual(self.camera.queued, 0)

    def test_steps_the_picture_did_not_show_are_reported(self) -> None:
        self.viewer._spots = {1: (300, 60)}
        self.viewer._aim.at = (0, 60)
        self.camera.at = (0, 60)
        self.camera.motion = lambda: 0
        self.camera.frame = None
        self.viewer.go_position(1)
        self.drain()
        self.assertIn("the picture did not move", self.viewer.status.get())
        self.assertIsNone(self.viewer._aim.at)

    def test_go_matches_the_stored_view_when_steps_fall_short(self) -> None:
        self.viewer._view_scale = (-0.2, 0.2)
        self.corner()
        for _ in range(10):
            self.viewer.nudge(20, 0)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.store_position(1)
        self.assertEqual(self.camera.at, (200, 60))
        # The motor now turns only 85 % of each step: counting from the
        # corner lands at 170; the picture brings it back.
        self.camera.gain = 0.85
        self.viewer.find_corner()
        self.drain()
        self.viewer.go_position(1)
        self.drain()
        self.assertLessEqual(abs(self.camera.at[0] - 200), 10)
        self.assertIn("matched to the stored view", self.viewer.status.get())

    def test_stop_ends_the_move_and_says_so(self) -> None:
        self.viewer._spots = {1: (300, 90)}
        self.viewer._aim.at = (0, 60)
        self.viewer.go_position(1)
        self.viewer.stop_route()
        self.assertIsNone(self.viewer._route)
        self.assertIn("Stopped: Going to position 1", self.viewer.status.get())
        self.assertIsNone(self.viewer._aim.at)

    def test_a_new_move_says_what_it_stopped(self) -> None:
        self.viewer._spots = {1: (300, 90), 2: (100, 60)}
        self.viewer._aim.at = (0, 60)
        self.viewer.go_position(1)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.go_position(2)
        self.assertIn("(stopped: Going to position 1)", self.viewer.status.get())

    def test_store_offers_each_slot_in_a_menu(self) -> None:
        with mock.patch("tkinter.Menu.tk_popup") as popup,                 mock.patch.object(self.viewer, "measure_range") as measure:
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
            [f"Store this view as position {n}" for n in range(1, 5)]
            + ["Measure range with the picture (Watch on)"],
        )
        # The last item measures the range with the picture (#209).
        menu.invoke(menu.index("end"))
        measure.assert_called_once()

    def test_buttons_for_corner_calibrate_home_restart(self) -> None:
        spots = self.viewer._store_button.master
        # The step slider's frame shares the grid and has no text (#213).
        texts = {w.cget("text") for w in spots.winfo_children() if "text" in w.keys()}
        self.assertTrue({"Find corner", "Calibrate", "Home", "Restart"} <= texts)

    def test_small_actions_say_what_they_did(self) -> None:
        self.viewer.motion_alert.set(True)
        self.viewer._apply_alert()
        self.assertEqual(self.viewer.status.get(), "Motion alert on")
        self.viewer._zoom_reset()
        self.assertEqual(self.viewer.status.get(), "Zoom 1x, the whole picture")
        self.viewer.watch.set(False)
        self.viewer._toggle_watch()
        self.assertEqual(self.viewer.status.get(), "Watch off")
        with mock.patch("mipc_local.app.messagebox.askokcancel", return_value=False):
            self.viewer.restart_camera()
        self.assertEqual(self.viewer.status.get(), "Restart cancelled")

    def test_a_move_keeps_the_status_line_from_the_watch_line(self) -> None:
        self.viewer._spots = {1: (300, 90)}
        self.viewer._aim.at = (0, 60)
        self.viewer.go_position(1)
        said = self.viewer.status.get()
        self.viewer._said_at -= 60
        self.viewer._watch_say("Watching 14.0 fps")
        self.assertEqual(self.viewer.status.get(), said)

    def test_popups_open_in_the_middle_of_the_window(self) -> None:
        from mipc_local.app import center_window

        self.root.deiconify()
        self.root.geometry("800x600+300+200")
        self.root.update()
        popup = tk.Toplevel(self.root)
        popup.geometry("200x100")
        center_window(popup, self.root)
        popup.update()
        x = popup.winfo_rootx() + popup.winfo_width() // 2
        y = popup.winfo_rooty() + popup.winfo_height() // 2
        mx = self.root.winfo_rootx() + self.root.winfo_width() // 2
        my = self.root.winfo_rooty() + self.root.winfo_height() // 2
        self.assertLessEqual(abs(x - mx), 20)
        self.assertLessEqual(abs(y - my), 40)
        # Moved with the main window.
        self.viewer._popups.append(popup)
        self.root.geometry("800x600+500+250")
        self.root.update()
        self.viewer._recenter_popups(mock.Mock(widget=self.root))
        popup.update()
        x = popup.winfo_rootx() + popup.winfo_width() // 2
        mx = self.root.winfo_rootx() + self.root.winfo_width() // 2
        self.assertLessEqual(abs(x - mx), 20)
        popup.destroy()
        self.root.withdraw()

    def test_patrol_runs_without_the_picture(self) -> None:
        # Without the picture Patrol still runs: the corner needs none (#209).
        self.viewer._spots = {1: (100, 60), 2: (200, 60)}
        self.viewer._frame_at = -100.0
        self.live = False
        self.viewer.patrol.set(True)
        self.viewer._apply_patrol()
        self.drain(until=lambda: self.camera.at == (100, 60))
        self.assertTrue(self.viewer.patrol.get())
        self.assertEqual(self.camera.calls[0], ("nudge", -700, -220))

    def test_a_replacement_without_the_picture_finds_the_corner(self) -> None:
        self.viewer._spots = {1: (300, 90), 2: (100, 60)}
        self.viewer._aim.at = (0, 60)
        self.live = False
        self.viewer._frame_at = -100.0
        self.viewer.go_position(1)
        # Replaced half way, the count is lost; the new Go turns to the
        # corner first, with no picture needed (#209).
        self.viewer.go_position(2)
        self.drain()
        self.assertEqual(self.camera.at, (100, 60))
        self.assertIn("At position 2", self.viewer.status.get())

    def test_a_second_find_corner_starts_again(self) -> None:
        from mipc_local.aim import HOME_RAISE

        self.corner()
        self.viewer.nudge(40, 0)
        self.corner()
        self.assertEqual(self.viewer._aim.at, (0, HOME_RAISE))
        self.assertEqual(self.camera.at, (0, HOME_RAISE))

    def test_calibrate_measures_the_motor_speed(self) -> None:
        self.camera = Camera(speed=20.0)
        self.viewer.session = self.camera
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain(limit=5000)
        self.assertTrue(self.viewer.status.get().startswith("Range measured"), self.viewer.status.get())
        speed = self.viewer._speed
        self.assertIsNotNone(speed)
        # The real speed is 20. The estimate may err low (longer waits),
        # never high (waits too short, which would queue moves).
        self.assertTrue(5 <= speed[0] <= 20 and 5 <= speed[1] <= 20, speed)
        saved = json.loads(self.file.read_text(encoding="utf-8"))["motor_speed"]
        self.assertEqual(saved, [round(n, 2) for n in speed])
        self.assertEqual(self.camera.queued, 0)

    def test_a_step_waits_as_long_as_the_motor_needs(self) -> None:
        from mipc_local.app import PICTURE_LAG_S, SETTLE_MIN_S

        self.viewer._speed = None
        self.assertEqual(self.viewer._step_wait((150, 45)), SETTLE_MIN_S)
        self.viewer._speed = (10.0, 5.0)
        # The motor's time and half a second; the picture's lag goes on
        # the time at the capped pan speed (#221), here far shorter.
        self.assertAlmostEqual(self.viewer._step_wait((150, 0)), 15.5)
        # A steep line runs at the tilt's speed either way: the lag shows.
        self.assertAlmostEqual(self.viewer._step_wait((0, 45)), 9.0 + 0.5 + PICTURE_LAG_S)
        # A short step: the motor and the lag fit inside SETTLE_MIN_S.
        self.assertEqual(self.viewer._step_wait((1, 1)), SETTLE_MIN_S)
        self.assertEqual(self.viewer._step_wait((5, 5)), SETTLE_MIN_S)
        self.assertAlmostEqual(self.viewer._step_wait((10, 10)), 200 ** 0.5 / 5 + 0.5 + PICTURE_LAG_S)
        # The owner's measured speed: a 255-step Go waits as before (6.41
        # s); at the learned cap, the motor, half a second and the lag.
        self.viewer._speed = (43.15, 28.62)
        self.assertAlmostEqual(self.viewer._step_wait((255, 0)), 255 / 43.15 + 0.5)
        self.viewer._speed = (70.0, 28.62)
        self.assertAlmostEqual(self.viewer._step_wait((255, 0)), 255 / 70 + 0.5 + PICTURE_LAG_S)

    def test_every_end_of_a_move_closes_its_window(self) -> None:
        closed = []
        busy = mock.Mock(close=lambda: closed.append(1), set_text=lambda _t: None)
        with mock.patch.object(self.viewer, "_open_notice", return_value=busy):
            self.viewer._spots = {1: (300, 90)}
            self.viewer._aim.at = (0, 60)
            self.viewer.go_position(1)
            self.viewer._route_cancel()
        self.assertEqual(closed, [1])
        self.assertIsNone(self.viewer._route_busy)

    def test_the_settings_restart_forgets_the_aim(self) -> None:
        from mipc_local.settings import SettingsWindow

        host = mock.Mock()
        win = SettingsWindow.__new__(SettingsWindow)
        win.host = host
        win.window = self.root
        win.status = tk.StringVar(master=self.root, value="")
        win._call = lambda _name: None
        with mock.patch("mipc_local.settings.messagebox.askokcancel", return_value=True):
            win.restart()
        host.camera_restarting.assert_called_once()
        host.camera_restarted.assert_called_once()

    def test_a_refused_restart_keeps_the_aim(self) -> None:
        from mipc_local.hardware import HardwareError

        def refuse() -> None:
            raise HardwareError("err.busy")

        self.camera.restart = refuse
        self.viewer._aim.at = (100, 60)
        with mock.patch("mipc_local.app.messagebox.askokcancel", return_value=True):
            self.viewer.restart_camera()
        self.assertEqual(self.viewer._aim.at, (100, 60))

    def test_picture_keeps_its_height(self) -> None:
        self.root.deiconify()
        self.root.update()
        self.assertGreaterEqual(self.viewer.stage.winfo_height(), 115)
        self.root.withdraw()

    def _store_then_slip(self, slip: int) -> None:
        """Position 1 stored at (200, 60), then Find corner and a hand
        step (a place the picture did not confirm), with the motor
        ``slip`` steps further on than the count says."""
        self.viewer._view_scale = (-0.2, 0.2)
        self.corner()
        for _ in range(10):
            self.viewer.nudge(20, 0)
        self.drain()
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.store_position(1)
        self.assertEqual(self.viewer._spots[1], (200, 60))
        self.corner()
        self.viewer.nudge(10, 0)
        self.drain()
        # The count says 10; the motor really stopped further on.
        self.camera.at = (10 + slip, 60)
        self.viewer._last_frame = self.camera.frame()

    def test_a_step_or_two_off_is_corrected_and_the_count_set(self) -> None:
        # Three steps is 0.6 thumbnail px: a whole-pixel match (#199).
        self._store_then_slip(3)
        status = self._go()
        self.assertEqual(self.camera.at, (200, 60), status)
        self.assertTrue(status.startswith("At position 1"), status)
        # The view is the stored one: the count is the stored position.
        # Set from a stored number, it is not a confirmed place.
        self.assertEqual(self.viewer._aim.at, (200, 60))
        self.assertIsNone(self.viewer._verified_at)
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertIn("fine rest (-3.", log)
        self.assertIn("count set to the stored position (200, 60), was (197, 60)", log)
        # The next Go away and back is one move each way.
        self.viewer._spots[2] = (100, 60)
        self.viewer.go_position(2)
        self.drain()
        before = self.nudges()
        self.assertEqual(self._go(), "At position 1")
        self.assertEqual(self.nudges() - before, 1)

    def test_the_fraction_is_tried_once(self) -> None:
        # A motor that does not turn for steps this small: the leftover
        # stays, and another try would follow forever (#199).
        self._store_then_slip(3)
        turn = self.camera.nudge

        def coarse(x, y):
            if max(abs(x), abs(y)) < 4:
                self.camera.calls.append(("nudge", x, y))
                return
            turn(x, y)

        self.camera.nudge = coarse
        # The view jitters a little between looks, as the owner's does.
        import mipc_local.app as app

        real, looks = app.subpixel, []

        def jitter(*args):
            found = real(*args)
            looks.append(1)
            # Back and forth by 0.05 of a step (0.01 px here, at 0.2 px a
            # step), as the owner's still view does.
            bump = 0.01 if len(looks) % 2 else -0.01
            return None if found is None else (found[0] + bump, found[1])

        with mock.patch.object(app, "subpixel", jitter):
            self.viewer.go_position(1)
            self.drain(until=lambda: self.viewer._route is None)
        self.assertIsNone(self.viewer._route)
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("fine step"), 1)
        # The step that never happened is not in the count (#200 review).
        self.assertIn("the camera did not take (-3, 0)", log)
        # Its shift never showed, so it waited the whole floor (#207).
        self.assertGreaterEqual(min(self._took("fine")), 3.0)
        self.assertEqual(self.viewer._aim.at, (200, 60))
        self.assertEqual(self.camera.at, (203, 60))
        self.assertIn("matched", self.viewer.status.get())

    def test_a_small_offset_from_a_confirmed_place_is_learned(self) -> None:
        # The view is at 200 but was stored as 198 (#200 review): from the
        # corner the count is right, so it stays, and the position learns.
        self._stored_at_200(198)
        status = self._go()
        self.assertEqual(self.camera.at, (200, 60), status)
        self.assertEqual(self.viewer._aim.at, (200, 60))
        self.assertEqual(self.viewer._spots[1], (198, 60))
        self.corner()
        self.assertIn("kept", self._go())
        self.assertEqual(self.viewer._spots[1], (200, 60))
        self.corner()
        log = self.file.parent / "moves.log"
        seen = len(log.read_text(encoding="utf-8"))
        self.assertEqual(self._go(), "At position 1")
        self.assertNotIn("fine step", log.read_text(encoding="utf-8")[seen:])

    def test_a_count_set_from_a_slot_is_not_confirmed_by_it(self) -> None:
        # The view is at 200, stored as 198; slot 2 has no stored view.
        self._stored_at_200(198)
        self.viewer._spots[2] = (100, 60)
        self._go()
        self.viewer.go_position(2)
        self.drain()
        self._go()  # from an unconfirmed place: the count is set to 198
        self.assertEqual(self.viewer._aim.at, (198, 60))
        self._go()  # no correction, but only by those same numbers
        self.assertIsNone(self.viewer._verified_at)
        # The stops confirm again, and end it.
        self.corner()
        self.assertIsNone(self.viewer._anchored)

    def test_a_small_and_a_large_fix_do_not_agree(self) -> None:
        # (1, 0) then (5, 0): within 6, but one of them is small (#200).
        self.viewer._spots = {1: (200, 60)}
        self.viewer._pending_keep[1] = (1, 0)
        self.viewer._aim.at = (205, 60)
        route = {"slot": 1, "aimed": (200, 60), "from_verified": True}
        self.assertEqual(self.viewer._keep_matched(route), "")
        self.assertEqual(self.viewer._spots[1], (200, 60))
        # Two large ones within 6 still agree.
        self.viewer._pending_keep[1] = (9, 0)
        self.viewer._aim.at = (205, 60)
        self.assertIn("kept", self.viewer._keep_matched(route))

    def _ignore_small_steps(self) -> None:
        turn = self.camera.nudge

        def coarse(x, y):
            if max(abs(x), abs(y)) < 4:
                self.camera.calls.append(("nudge", x, y))
                return
            turn(x, y)

        self.camera.nudge = coarse

    def test_a_step_the_camera_did_not_take_leaves_the_count(self) -> None:
        # From the corner, a confirmed place: the count is the camera's,
        # and a small step it ignores must not move the count (#200).
        self._stored_at_200(197)
        self._ignore_small_steps()
        self._go()
        self.assertEqual(self.viewer._aim.at, self.camera.at)

    def test_landing_as_far_the_other_side_within_the_jitter_is_a_match(self) -> None:
        import mipc_local.app as app

        # The tweak overshoots to the same distance the other side, and
        # the second look reads a tenth of a step more: jitter, not worse.
        self._store_then_slip(3)
        turn = self.camera.nudge
        self.camera.nudge = lambda x, y: turn(2 * x, 2 * y) if 0 < max(abs(x), abs(y)) < 4 else turn(x, y)
        real, looks = app.subpixel, []

        def jitter(*args):
            found = real(*args)
            looks.append(1)
            bump = 0.02 if len(looks) > 1 else 0.0
            return None if found is None else (found[0] - bump if found[0] < 0 else found[0] + bump, found[1])

        with mock.patch.object(app, "subpixel", jitter):
            status = self._go()
        self.assertIn("matched to the stored view", status)

    def test_small_fixes_far_apart_are_not_kept(self) -> None:
        # Within 6 steps would let any two motor errors move a position.
        self._stored_at_200(198)
        self.viewer._pending_keep[1] = (0, 0)
        self._go()
        self.assertEqual(self.viewer._spots[1], (198, 60))

    def test_a_tweak_that_overshoots_is_not_a_match(self) -> None:
        self._store_then_slip(3)
        turn = self.camera.nudge

        def overshoot(x, y):
            if 0 < max(abs(x), abs(y)) < 4:
                return turn(3 * x, 3 * y)
            return turn(x, y)

        self.camera.nudge = overshoot
        status = self._go()
        self.assertIn("view not matched (the last correction did not bring it closer)", status)
        self.assertIsNone(self.viewer._verified_at)
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertNotIn("count set to", log)

    def test_less_than_a_step_off_is_left_alone(self) -> None:
        # Half a step: no move could make it better.
        self._store_then_slip(0)
        log = self.file.parent / "moves.log"
        seen = len(log.read_text(encoding="utf-8"))
        self.assertEqual(self._go(), "At position 1")
        self.assertNotIn("fine step", log.read_text(encoding="utf-8")[seen:])
        self.assertEqual(self.viewer._aim.at, (200, 60))

    def test_a_large_correction_does_not_set_the_count(self) -> None:
        # Twenty steps is a stored position off, not the motor (#173).
        self._store_then_slip(20)
        status = self._go()
        self.assertIn("matched to the stored view", status)
        self.assertNotEqual(self.viewer._aim.at, (200, 60))
        self.assertIsNone(self.viewer._verified_at)
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertNotIn("count set to", log)

    def _pad_button(self, text: str):
        found = []

        def walk(widget):
            for child in widget.winfo_children():
                if isinstance(child, ttk.Button) and child.cget("text") == text:
                    found.append(child)
                walk(child)

        walk(self.root)
        self.assertEqual(len(found), 1, text)
        return found[0]

    def test_diagonal_buttons_and_keys(self) -> None:
        # Each diagonal button and key moves both ways at once (#207).
        size = self.viewer._step_size()
        for text, move in (("Up-left", (-1, 1)), ("Up-right", (1, 1)),
                           ("Down-left", (-1, -1)), ("Down-right", (1, -1))):
            self.camera.calls.clear()
            self.viewer._free_at = 0.0
            self._pad_button(text).invoke()
            self.assertEqual(self.camera.calls, [("nudge", move[0] * size, move[1] * size)], text)
        from mipc_local.app import ARROW_MOVES

        for key, move in (("Home", (-1, 1)), ("Prior", (1, 1)), ("End", (-1, -1)),
                          ("Next", (1, -1)), ("KP_8", (0, 1)), ("KP_3", (1, -1))):
            self.assertEqual(ARROW_MOVES[key], move, key)
        self.camera.calls.clear()
        self.viewer._free_at = 0.0
        self.viewer._arrow(mock.Mock(widget=self.viewer.stage), ARROW_MOVES["Next"])
        self.assertEqual(self.camera.calls, [("nudge", size, -size)])

    def test_the_number_pad_moves_with_num_lock_on(self) -> None:
        # Tk on Windows calls number pad 7 "7"; its key code is the pad's.
        size = self.viewer._step_size()
        self.viewer._aim.at = (300, 100)
        self.viewer._number_pad(mock.Mock(widget=self.viewer.stage, keycode=0x67))
        self.assertEqual(self.camera.calls, [("nudge", -size, size)])
        # The 7 above the letters is not a move.
        self.assertIsNone(self.viewer._number_pad(mock.Mock(widget=self.viewer.stage, keycode=0x37)))
        self.assertEqual(len(self.camera.calls), 1)

    def test_the_browser_page_moves_diagonally(self) -> None:
        from mipc_local.web import app_page

        size = self.viewer._step_size()
        self.viewer._web_action("nudge", {"value": "up-left"})
        self.assertEqual(self.camera.calls[-1], ("nudge", -size, size))
        page = app_page({}, "token").decode("utf-8")
        for value in ("up-left", "up-right", "down-left", "down-right"):
            self.assertIn(f'value="{value}"', page)

    def test_the_readout_follows_the_turn(self) -> None:
        from mipc_local.app import position_line

        self.assertEqual(position_line(None, 1.0), "Pan ? · Tilt ?\nZoom 1×")
        self.assertEqual(position_line((117.4, 38.6), 2.5), "Pan 117 · Tilt 39\nZoom 2.5×")
        self.viewer._refresh_position()
        self.assertTrue(self.viewer.position_text.get().startswith("Pan ?"))
        self._hand()
        self.viewer._refresh_position()
        self.assertTrue(self.viewer.position_text.get().startswith("Pan 300 · Tilt 100"))
        start = self.clock
        # 54 steps a second: 27 steps take half a second.
        self.viewer.nudge(54, 0)
        self.clock = start + 0.5
        self.viewer._refresh_position()
        self.assertTrue(self.viewer.position_text.get().startswith("Pan 327 ·"), self.viewer.position_text.get())
        self.drain()
        self.assertTrue(self.viewer.position_text.get().startswith("Pan 354 · Tilt 100"))
        self.assertIsNone(self.viewer._turn)
        # A second press while the first still turns starts from where the
        # readout is, not where the count already is (#208 review).
        self.viewer._free_at = 0.0
        start = self.clock
        self.viewer.nudge(54, 0)
        self.clock = start + 0.5
        self.viewer._free_at = 0.0
        self.viewer.nudge(54, 0)
        self.viewer._refresh_position()
        self.assertTrue(self.viewer.position_text.get().startswith("Pan 381 ·"), self.viewer.position_text.get())
        self.drain()
        # A failed press loses the aim, and the readout says so.
        self.camera.fail = True
        self.viewer._free_at = 0.0
        self.viewer.nudge(10, 0)
        self.assertTrue(self.viewer.position_text.get().startswith("Pan ? · Tilt ?"))
        self.camera.fail = False
        self.viewer._aim.at = (354, 100)
        # The view's zoom shows too.
        self.viewer._zoom = 2.0
        self.viewer._refresh_position()
        self.assertTrue(self.viewer.position_text.get().endswith("Zoom 2×"))

    def _took(self, kind: str) -> list[float]:
        import re

        log = (self.file.parent / "moves.log").read_text(encoding="utf-8").splitlines()
        took = []
        for line, after in zip(log, log[1:]):
            if f" {kind} step=" in line and "took=" in after:
                took.append(float(re.search(r"took=([0-9.]+)s", after).group(1)))
        return took

    def test_a_small_correction_is_done_when_its_shift_shows(self) -> None:
        # Too small for the meter, it waited the whole 3 s floor (#207).
        self._store_then_slip(3)
        self.viewer._speed = (54.0, 28.7)
        self._go()
        self.assertEqual(self.camera.at, (200, 60))
        took = self._took("fine")
        self.assertTrue(took and max(took) < 2.0, took)

    def test_each_step_starts_without_an_old_look(self) -> None:
        # A look from the step before would pass the "same at two looks"
        # check on the new step's first look (#208 review).
        self._store_then_slip(3)
        sent = []
        real = self.viewer._step_done

        def spy(route):
            sent.append(route.get("last_look"))
            return real(route)

        self.viewer._step_done = spy
        send = self.viewer._route_next

        def stale(gen):
            # A look left from an earlier step, just as the next is sent.
            if self.viewer._route is not None and self.viewer._route["phase"] == "fine":
                self.viewer._route["last_look"] = (9.0, 9.0)
            send(gen)

        self.viewer._route_next = stale
        self._go()
        self.assertTrue(sent)
        self.assertIsNone(sent[0])

    def test_a_picture_still_changing_is_not_done(self) -> None:
        import mipc_local.app as app

        # Near the step's shift, but different at each look: still turning.
        self._store_then_slip(3)
        real, looks = app.subpixel, []

        def wobble(*args):
            found = real(*args)
            looks.append(1)
            if found is None or self.viewer._route is None or self.viewer._route["phase"] != "fine":
                return found
            return found[0] + (0.2 if len(looks) % 2 else -0.2), found[1]

        with mock.patch.object(app, "subpixel", wobble):
            self._go()
        self.assertGreaterEqual(min(self._took("fine")), 3.0)

    def test_a_long_move_still_waits_its_motor_time(self) -> None:
        # Ending a Go's move on the meter alone sent corrections while the
        # camera still turned (#208 review): it waits the motor time.
        self.camera = Camera(at=(350, 60), speed=70.0)
        self.viewer.session = self.camera
        self.viewer._aim.far = (700, None)
        self.viewer._aim.at = (350, 60)
        self.viewer._speed = (43.0, 28.0)
        self.viewer._spots = {1: (95, 60)}
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(self.camera.at, (95, 60))
        self.assertGreaterEqual(self._took("target")[0], 255 / 43 + 0.5)
        self.assertEqual(self.camera.queued, 0)

    def test_web_position(self) -> None:
        self.viewer._spots = {4: (20, 0)}
        self.viewer._web_action("position", {"value": "4"})
        self.viewer._web_action("position", {"value": "9"})
        self.viewer._web_action("position", {"value": "x"})
        self.viewer._web_action("position", {"value": "²"})
        self.drain()
        self.assertEqual(self.camera.at, (20, 0))

    def _plain_below(self, height: int) -> None:
        """Below tilt ``height`` the view is plain (a desk, a floor): a
        turn changes 15 % of the picture and matches loosely (#192)."""
        motion = self.camera.motion
        self.camera.motion = lambda: min(motion(), 15) if self.camera.at[1] < height else motion()
        real = self.viewer._shift_from

        def loose(before):
            found = real(before)
            if found is None or self.camera.at[1] >= height:
                return found
            dx, dy, _cost, still = found
            return dx, dy, 0.8 * still, still

        self.viewer._shift_from = loose

    def _calibrated_right(self) -> None:
        """Calibrate finished, the tilt count where the camera is: the
        bottom stop was found where it is, not a step early (#205)."""
        self.assertTrue(self.viewer.status.get().startswith("Range measured"), self.viewer.status.get())
        self.assertEqual(self.viewer._aim.at, self.camera.at)
        self.assertIsNone(self.viewer._aim.far[1])

    def test_a_plain_view_low_down_still_counts_the_steps(self) -> None:
        self._plain_below(60)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain(limit=5000)
        self._calibrated_right()

    def test_a_shift_agrees_only_with_steps_like_it(self) -> None:
        from mipc_local.app import Viewer

        self.assertTrue(Viewer._agrees([18, 17], 17))
        self.assertTrue(Viewer._agrees([-51, -50, -52], -30))
        self.assertFalse(Viewer._agrees([18, 17], 0))
        self.assertFalse(Viewer._agrees([18, 17], -17))
        self.assertFalse(Viewer._agrees([18, 17], 8))
        self.assertFalse(Viewer._agrees([18, 17], 30))
        self.assertFalse(Viewer._agrees([], 17))

    def test_a_seen_move_does_not_wait_for_the_lag_floor(self) -> None:
        from mipc_local.app import SETTLE_MIN_S

        self.viewer._aim.far = (700, 200)
        self.viewer._aim.at = (300, 100)
        self.camera.at = (300, 100)
        self.viewer._speed = (54.0, 28.7)
        self.viewer._spots = {1: (300, 130)}
        self.viewer._last_frame = self.camera.frame()
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is None)
        self.assertEqual(self.camera.at, (300, 130))
        # The turn shows for a second (the meter's hold), then it is still,
        # and the picture shows its shift.
        self.assertLess(self.clock, SETTLE_MIN_S)

    def test_a_lagging_picture_still_waits_for_the_move_to_show(self) -> None:
        self.camera.lag = 2.0
        self.viewer._aim.far = (700, 200)
        self.viewer._aim.at = (300, 100)
        self.camera.at = (300, 100)
        self.viewer._speed = (54.0, 28.7)
        self.viewer._spots = {1: (300, 110)}
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is None)
        # Seen at 2 s, shown for a second more, then still.
        self.assertGreater(self.clock, 3.0)
        self.assertNotIn("did not move", self.viewer.status.get())

    def _hand(self) -> None:
        self.viewer._aim.far = (700, 200)
        self.viewer._aim.at = (300, 100)
        self.camera.at = (300, 100)
        self.viewer._speed = (54.0, 28.7)

    def test_quick_presses_are_all_sent(self) -> None:
        self._hand()
        for _ in range(3):
            self.viewer.nudge(0, 10)
        self.assertEqual(self.nudges(), 2)
        self.drain()
        self.assertEqual(self.camera.at, (300, 130))
        self.assertEqual(self.viewer._aim.at, (300, 130))
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertIn("hand step=(0, 10) aim=(300, 130)", log)
        # The send time, so the camera's part of the lag can be split off.
        self.assertRegex(log, r"hand step=\(0, 10\) aim=\(300, 110\) sent=\d+ms")

    def _play(self) -> None:
        """A camera with the owner's gear play, and the viewer's slack on."""
        self.camera = Camera(at=(300, 100), play=SLACK)
        self.viewer.session = self.camera
        self.viewer._slack = SLACK
        self._hand()

    def test_a_hand_press_that_turns_back_adds_the_play(self) -> None:
        self._play()
        self.viewer.nudge(10, 5)
        self.drain()
        self.viewer.nudge(-10, -5)
        self.drain()
        # Two and three steps more on the axes that turned back (#203).
        self.assertEqual(self.camera.calls[-1], ("nudge", -12, -8))
        self.assertEqual(self.camera.at, (300, 100))
        self.assertEqual(self.viewer._aim.at, (300, 100))
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertRegex(log, r"hand step=\(-10, -5\) aim=\(300, 100\) sent=\d+ms slack=\(-2, -3\)")

    def test_a_press_the_same_way_or_a_first_press_adds_nothing(self) -> None:
        self._play()
        # Which way the gears were last turned is not known yet.
        self.viewer.nudge(-10, 0)
        self.drain()
        self.viewer.nudge(-10, 0)
        self.drain()
        self.assertEqual(self.camera.calls, [("nudge", -10, 0), ("nudge", -10, 0)])
        # Only the axis that turns back takes the play.
        self.viewer.nudge(5, -5)
        self.drain()
        self.assertEqual(self.camera.calls[-1], ("nudge", 7, -5))

    def test_without_the_slack_a_press_back_falls_short(self) -> None:
        # The camera the slack is for: a press back turns less than sent.
        self._play()
        self.viewer._slack = (0, 0)
        self.viewer.nudge(10, 0)
        self.drain()
        self.viewer.nudge(-10, 0)
        self.drain()
        self.assertEqual(self.camera.at, (302, 100))

    def test_a_go_sets_which_way_the_gears_were_turned(self) -> None:
        self._play()
        self.viewer._view_scale = (-0.2, 0.2)
        # Find corner ends turned down and left, then raises the view.
        self.corner()
        self.viewer.nudge(5, 5)
        self.drain()
        self.assertEqual(self.camera.calls[-1], ("nudge", 7, 5))

    def _go_back_short(self, slack: tuple[int, int]) -> tuple[str, str]:
        """Store (300, 100), press right, then Go back on a camera whose
        gears have play and that is 12 steps left of the count: the Go's
        move ends 10 steps past the view, and the correction turns back."""
        self._play()
        self.viewer._slack = slack
        self._timed = []
        real = self.viewer._motor_seconds
        self.viewer._motor_seconds = lambda step, speed=None: (self._timed.append(tuple(step)), real(step, speed))[1]
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.store_position(1)
        self.viewer.nudge(20, 0)
        self.drain()
        self.camera.at = (308, 100)
        self.viewer._last_frame = self.camera.frame()
        log = self.file.parent / "moves.log"
        seen = len(log.read_text(encoding="utf-8"))
        status = self._go()
        return status, log.read_text(encoding="utf-8")[seen:]

    def test_a_correction_that_turns_back_adds_the_play(self) -> None:
        status, log = self._go_back_short(SLACK)
        self.assertIn("matched to the stored view", status)
        self.assertEqual(self.camera.at, (300, 100), log)
        # The correction is sent with the play on top, and is the only one
        # (#203).
        self.assertIn("fine step=(10, 0) aim=(310, 100) pos=[None, None] slack=(2, 0)", log)
        self.assertEqual(log.count("fine step="), 1, log)
        self.assertIn((12, 0), self._timed)

    def test_without_the_slack_a_correction_back_falls_short(self) -> None:
        _status, log = self._go_back_short((0, 0))
        # The play eats 2 of the 10: a second correction, 1.5 s or more.
        self.assertIn("fine step=(10, 0)", log)
        self.assertEqual(log.count("fine step="), 2, log)

    def _rested(self) -> None:
        self._hand()
        self.clock = 10.0
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock

    def _hands_log(self) -> list[str]:
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        return [line for line in log.splitlines() if "hands turned=" in line]

    def test_a_batch_opens_only_from_a_camera_at_rest(self) -> None:
        # A stopped Go's end still shows in the picture (#217 review).
        self._rested()
        # Done turning half a second ago: free to send, but its picture
        # may still be on the way (HANDS_SETTLE_S, #270).
        self.viewer._free_at = self.clock - 0.5
        self.viewer.nudge(5, 0)
        self.assertEqual(self.nudges(), 1)
        self.assertIsNone(self.viewer._hands)
        self.clock = 20.0
        self.viewer._frame_at = self.clock
        self.viewer.nudge(5, 0)
        self.assertIsNotNone(self.viewer._hands)
        # It looks again at least HANDS_SETTLE_S after the turn.
        from mipc_local.app import HANDS_SETTLE_S

        done = [when for when, _id, fn in self.queue if getattr(fn, "__name__", "") == "_hands_done"]
        self.assertEqual(len(done), 1)
        self.assertGreaterEqual(done[0], self.clock + HANDS_SETTLE_S)

    def test_a_batch_is_measured_from_the_picture_before_the_send(self) -> None:
        # A slow send: by the time it returns, the camera's picture already
        # shows the turn, as it can since #259 (#274).
        self._rested()
        turn = self.camera.nudge

        def nudge(x: int, y: int) -> None:
            turn(x, y)
            self.viewer._last_frame = self.camera.frame()

        self.camera.nudge = nudge
        self.viewer.nudge(20, 0)
        self.drain()
        lines = self._hands_log()
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"turned=\(\+(19\.[5-9]|20\.\d), ")

    def test_a_batch_opens_a_second_after_the_camera_stopped(self) -> None:
        # Its picture shows the turn within 0.4 s since #259 (#270).
        self._rested()
        self.viewer._free_at = self.clock - 1.0
        self.viewer.nudge(5, 0)
        self.assertIsNotNone(self.viewer._hands)

    def test_no_batch_opens_without_a_picture(self) -> None:
        self._rested()
        self.viewer._last_frame = None
        self.viewer.nudge(5, 0)
        self.assertIsNone(self.viewer._hands)

    def test_a_batch_does_not_look_during_the_next_press_s_send(self) -> None:
        # The send runs the window's timers: an open batch's look due while
        # a press with a late reply goes out would see that press too, and
        # the count would take it as the batch's own turn (#276).
        self._rested()
        self.viewer.nudge(20, 0)
        due = [when for when, _id, fn in self.queue if getattr(fn, "__name__", "") == "_hands_done"][0]
        self.drain(limit=due - 0.3)
        self.clock = due - 0.3
        self.camera.clock = self.clock
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        real = self.viewer._camera_call
        late = due + 0.2

        def call(fn):
            value = real(fn)
            # The reply came late; the window ran its timers meanwhile.
            self.clock = self.camera.clock = self.viewer._frame_at = late
            self.viewer._last_frame = self.camera.frame()
            for item in sorted(i for i in self.queue if i[0] <= late):
                if item in self.queue:
                    self.queue.remove(item)
                    item[2]()
            return value

        self.viewer._camera_call = call
        self.viewer.nudge(5, 0)
        self.viewer._camera_call = real
        self.drain()
        lines = self._hands_log()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("asked=(25, 0)", lines[0])
        self.assertIn("presses=2", lines[0])
        self.assertEqual(self.viewer._aim.at, self.camera.at)

    def test_asked_counts_what_the_stops_let_through(self) -> None:
        self._rested()
        self.viewer._aim.at = (3, 100)
        self.camera.at = (3, 100)
        self.viewer._last_frame = self.camera.frame()
        self.viewer.nudge(-20, 0)
        self.drain()
        lines = self._hands_log()
        self.assertEqual(len(lines), 1)
        self.assertIn("asked=(-3, 0)", lines[0])
        self.assertRegex(lines[0], r"turned=\(-3\.\d, [+-]0\.\d\)")

    def _log(self) -> str:
        return (self.file.parent / "moves.log").read_text(encoding="utf-8")

    def test_the_count_follows_the_pan_the_picture_shows(self) -> None:
        # A press turns 0.8 to 1.3 times its steps on the owner's camera;
        # the picture reads a pan to 0.4 steps (#265). Right and left.
        self._rested()
        self.camera.gain = 0.8
        self.viewer.nudge(20, 0)
        self.drain()
        self.assertEqual(self.camera.at, (316, 100))
        self.assertEqual(self.viewer._aim.at, (316, 100))
        self.assertIn("count follows the pan: -4, at (316, 100)", self._log())
        self.clock += 20
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer.nudge(-20, 0)
        self.drain()
        self.assertEqual(self.camera.at, (300, 100))
        self.assertEqual(self.viewer._aim.at, (300, 100))
        self.assertIn("count follows the pan: +4, at (300, 100)", self._log())

    def test_a_pan_far_off_or_as_asked_and_any_tilt_leave_the_count(self) -> None:
        self._rested()
        # Half the press: further off than a press turns (#265).
        self.camera.gain = 0.5
        self.viewer.nudge(20, 0)
        self.drain()
        self.assertEqual(self.camera.at, (310, 100))
        self.assertEqual(self.viewer._aim.at, (320, 100))
        # Tilt: its picture scale is not trusted yet (#269).
        self.clock += 20
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.camera.gain = 0.8
        self.viewer.nudge(0, 10)
        self.drain()
        self.assertEqual(self.camera.at, (310, 108))
        self.assertEqual(self.viewer._aim.at, (320, 110))
        self.assertNotIn("count follows", self._log())

    def test_a_pan_cut_at_a_stop_leaves_the_count_at_the_stop(self) -> None:
        # The count says 30 but the camera is at 24: a press past the left
        # stop puts both at 0, and the picture's 24 must not move the
        # count off the stop (#266 review).
        self._rested()
        self.viewer._aim.at = (30, 100)
        self.camera.at = (24, 100)
        self.viewer._last_frame = self.camera.frame()
        self.viewer.nudge(-40, 0)
        self.drain()
        self.assertEqual(self.camera.at, (0, 100))
        self.assertEqual(self.viewer._aim.at, (0, 100))
        self.assertNotIn("count follows", self._log())

    def test_only_a_clear_whole_step_on_a_pan_reading_follows(self) -> None:
        self._rested()
        # Under a whole step: rounding, not a miss.
        self.viewer._count_turned((20, 0), (19.2, 0.0))
        self.assertEqual(self.viewer._aim.at, (300, 100))
        # Off on the tilt, which was not pressed: the room, not this turn.
        self.viewer._count_turned((20, 0), (17.4, 1.8))
        self.assertEqual(self.viewer._aim.at, (300, 100))
        self.viewer._count_turned((20, 0), (17.4, 1.3))
        self.assertEqual(self.viewer._aim.at, (297, 100))
        # Further off than the limit, either way.
        self.viewer._count_turned((-20, 0), (-27.5, 0.0))
        self.assertEqual(self.viewer._aim.at, (297, 100))
        self.viewer._count_turned((-20, 0), (-26.6, 0.0))
        self.assertEqual(self.viewer._aim.at, (290, 100))
        # The log says what the count did: at the stop, nothing.
        self.viewer._aim.at = (1, 100)
        self.viewer._count_turned((-20, 0), (-24.0, 0.0))
        self.assertEqual(self.viewer._aim.at, (0, 100))
        self.assertIn("count follows the pan: -1, at (0, 100)", self._log())

    def test_no_count_to_follow_without_a_known_aim(self) -> None:
        self._rested()
        self.camera.gain = 0.8
        self.viewer._aim.at = None
        self.viewer.nudge(20, 0)
        self.drain()
        self.assertIsNone(self.viewer._aim.at)
        self.assertNotIn("count follows", self._log())

    def test_no_log_when_the_pictures_barely_overlap_or_the_room_changed(self) -> None:
        import mipc_local.app as app

        # 40 thumbnail px across and 16 down: under half of each picture
        # is left to compare (#217 review).
        self._rested()
        self.viewer.nudge(200, 80)
        self.drain()
        self.assertEqual(self._hands_log(), [])
        # A shift that matches no better than the room as it was.
        self.clock += 20
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        with mock.patch.object(app, "measure_shift", lambda _a, _b: (3, 0, 9.0, 10.0)):
            self.viewer.nudge(5, 0)
            self.drain()
        self.assertEqual(self._hands_log(), [])

    def test_the_way_is_kept_before_the_send_and_no_batch_while_a_go_runs(self) -> None:
        self._rested()
        seen = []
        turn = self.camera.nudge
        self.camera.nudge = lambda x, y: (seen.append(tuple(self.viewer._last_way)), turn(x, y))
        self.viewer.nudge(-5, 5)
        # A Go clicked while this goes out sends after it: its way wins.
        self.assertEqual(seen, [(-1, 1)])
        self.viewer._route = {"going": "Going to position 1"}
        self.viewer._hands_note((5, 0), (5, 0), True)
        self.assertIsNone(self.viewer._hands)
        self.viewer._route = None

    def test_a_tilt_beyond_the_search_or_no_speed_logs_nothing(self) -> None:
        # 130 tilt steps are 26 thumbnail px: past the 24 the search
        # reaches, though the pictures still overlap by more than half.
        self._rested()
        self.viewer._aim.at = (300, 50)
        self.camera.at = (300, 50)
        self.viewer._last_frame = self.camera.frame()
        self.viewer.nudge(0, 130)
        self.drain()
        self.assertEqual(self._hands_log(), [])
        # No motor speed: nothing says when the camera is at rest.
        self.clock += 20
        self.viewer._frame_at = self.clock
        self.viewer._speed = None
        self.viewer.nudge(5, 0)
        self.assertIsNone(self.viewer._hands)

    def test_a_press_that_turned_nothing_is_logged(self) -> None:
        import mipc_local.app as app

        # The play took all of it: no shift, which is what the log is for.
        self._rested()
        with mock.patch.object(app, "measure_shift", lambda _a, _b: (0, 0, 5.0, 5.0)):
            self.viewer.nudge(5, 0)
            self.drain()
        lines = self._hands_log()
        self.assertEqual(len(lines), 1)
        self.assertRegex(lines[0], r"turned=\([+-]0\.\d, [+-]0\.\d\) asked=\(5, 0\)")

    def test_a_press_while_a_go_goes_out_turns_in_full(self) -> None:
        # Stop and an arrow clicked while a Go's request is out: the Go's
        # step goes first, so the press turns back from it (#217 re-review).
        self._play()
        self.clock = 10.0
        self.viewer._last_way = [-1, 0]
        self.camera.way = [-1, 0]
        self.viewer._spots = {1: (400, 100)}
        real = self.viewer._camera_call
        clicked = []

        def call(fn: Callable[[], object]) -> object:
            value = real(fn)
            if self.viewer._route is not None and not clicked:
                clicked.append(True)
                self.viewer.stop_route()
                self.viewer.nudge(-10, 0)
            return value

        self.viewer._camera_call = call
        self.viewer.go_position(1)
        self.drain()
        self.clock += 10
        self.viewer.nudge(-10, 0)
        self.drain()
        self.assertEqual(self.camera.calls, [("nudge", 100, 0), ("nudge", -12, 0), ("nudge", -10, 0)])
        # The Go's own move lost the play (a Go's long move adds none);
        # both presses then turned their 10.
        self.assertEqual(self.camera.at, (378, 100))

    def test_a_failed_send_or_a_restart_forgets_the_way(self) -> None:
        self._play()
        self.clock = 10.0
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.nudge(10, 0)
        self.assertIsNotNone(self.viewer._hands)
        self.clock += 1.0
        self.viewer._frame_at = self.clock
        self.camera.fail = True
        self.viewer.nudge(-10, 0)
        self.assertEqual(self.viewer._last_way, [0, 0])
        # Its batch is dropped with it.
        self.assertIsNone(self.viewer._hands)
        self.drain()
        self.camera.fail = False
        self.viewer._aim.at = self.camera.at
        self.clock += 5
        self.viewer.nudge(-10, 0)
        # Not known which way the gears were left: no play added.
        self.assertEqual(self.camera.calls[-1], ("nudge", -10, 0))
        self.viewer._last_way = [1, 1]
        self.viewer.camera_restarted()
        self.assertEqual(self.viewer._last_way, [0, 0])
        # A Go whose send fails forgets it too.
        self.viewer._last_way = [1, 1]
        self.viewer._aim.at = self.camera.at
        self.viewer._spots = {1: (100, 100)}
        self.camera.fail = True
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(self.viewer._last_way, [0, 0])

    def test_the_motor_time_is_for_the_step_sent(self) -> None:
        self._play()
        timed = []
        real = self.viewer._motor_seconds
        self.viewer._motor_seconds = lambda step, speed=None: (timed.append(tuple(step)), real(step, speed))[1]
        self.viewer.nudge(10, 0)
        self.drain()
        self.clock += 5
        self.viewer.nudge(-10, 0)
        # The camera is free after the 12 steps sent, not the 10 asked.
        self.assertAlmostEqual(self.viewer._free_at - self.clock, 12 / 54.0, delta=0.005)
        self.assertIn((-12, 0), timed)

    def test_hand_presses_log_how_far_they_turned(self) -> None:
        self._hand()
        # The camera at rest for a while: the picture shows where it is.
        self.clock = 10.0
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.nudge(20, 0)
        self.viewer.nudge(5, 0)
        self.drain()
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertRegex(log, r"hands turned=\(\+25\.\d, [+-]0\.\d\) asked=\(25, 0\) sent=\(25, 0\) presses=2")
        # A Go between presses and the look: nothing is logged for them.
        self.clock += 5
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer.nudge(5, 0)
        self.assertIsNotNone(self.viewer._hands)
        self.viewer._spots = {1: (300, 100)}
        self.viewer.go_position(1)
        self.assertIsNone(self.viewer._hands)
        self.drain()
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertEqual(log.count("hands turned="), 1)

    def _picture_x(self) -> float:
        return self.viewer.stage.coords("picture")[0]

    def test_a_hand_press_moves_the_picture_at_once(self) -> None:
        self._hand()
        # One world px a step: a fifth of a thumbnail px; a pan right
        # moves the picture left (#211).
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        before = self.camera.frame()
        self.viewer._show_rgb(*before)
        middle = self._picture_x()
        self.viewer.nudge(20, 0)
        # The camera's own picture shows nothing yet; the shown one moves.
        self.clock = 0.5
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*before)
        shown = self.viewer._lead_scale[0] * 20 * 0.2
        self.assertAlmostEqual(self._picture_x(), middle - shown, delta=1.5)
        self.assertGreater(shown, 5)
        # The camera's picture shows the turn: the lead is taken back, and
        # ends once the picture stays there (#230).
        from mipc_local.lead import DONE_HOLD_S, GLIDE_S

        for now in (1.2, 1.21 + DONE_HOLD_S):
            self.clock = now
            self.viewer._frame_at = self.clock
            self.viewer._show_rgb(*self.camera.frame())
            self.assertAlmostEqual(self._picture_x(), middle, delta=1.5)
        self.assertFalse(self.viewer._lead.leading())
        self.clock += GLIDE_S
        self.viewer._show_rgb(*self.camera.frame())
        self.assertFalse(self.viewer._lead.active())
        self.assertEqual(self._picture_x(), middle)

    def test_a_turning_picture_is_not_shown_while_leading(self) -> None:
        # While the camera's picture shows the turn it is blurred and
        # matches a few pixels off: the window keeps the last still picture
        # where the lead puts it, and shows the next still one in the same
        # place. The lead compares pictures with their slow brightness
        # changes taken out (#237).
        self._hand()
        self.viewer._view_scale = (-0.2, 0.2)
        made: list[object] = []
        real = app_module.lead_thumb

        def spy(*args):
            made.append(args[1:])
            return real(*args)

        with mock.patch.object(app_module, "lead_thumb", spy):
            before = self.camera.frame()
            self.viewer._frame_at = self.clock
            self.viewer._show_rgb(*before)
            middle = self._picture_x()
            self.viewer.nudge(20, 0)
            self.assertEqual(len(made), 1)
            for now in (0.5, 0.57, 0.64):
                self.clock = now
                self.viewer._frame_at = now
                self.viewer._show_rgb(*before)
            self.assertEqual(len(made), 4)
            held = self.viewer._picture
            led = self._picture_x()
            self.assertLess(led, middle - 5)
            # Half way through the turn: not shown.
            self.camera.at = (310, 100)
            self.clock = 1.2
            self.viewer._frame_at = self.clock
            self.viewer._show_rgb(*self.camera.frame())
            self.assertIs(self.viewer._picture, held)
            self.assertAlmostEqual(self._picture_x(), led, delta=1.5)
            # Still at the end: shown where the camera's picture now is.
            self.camera.at = (320, 100)
            for now in (1.27, 1.34):
                self.clock = now
                self.viewer._frame_at = now
                self.viewer._show_rgb(*self.camera.frame())
            self.assertIsNot(self.viewer._picture, held)
            self.assertAlmostEqual(self._picture_x(), middle, delta=1.5)

    def test_a_held_picture_reaches_the_browser_and_shows_when_the_lead_stops(self) -> None:
        # The browser places no lead: it gets the camera's own picture while
        # the window holds one back. Stopping the lead (Watch off, a Go)
        # shows the camera's newest picture, not the one before its turn
        # (#238 review).
        self._hand()
        self.viewer._view_scale = (-0.2, 0.2)
        before = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*before)
        self.viewer.nudge(20, 0)
        for now in (0.9, 0.97, 1.04):
            self.clock = now
            self.viewer._frame_at = now
            self.viewer._show_rgb(*before)
        shown = self.viewer._picture
        self.camera.at = (310, 100)
        self.clock = 1.2
        self.viewer._frame_at = self.clock
        self.viewer._web_at = -1e9
        self.viewer._show_rgb(*self.camera.frame())
        self.assertIs(self.viewer._picture, shown)
        held = self.viewer._held
        self.assertIsNotNone(held)
        self.assertIs(self.viewer._web_raw, held)
        self.viewer._lead_stop()
        self.assertIs(self.viewer._picture, held)
        self.assertIsNone(self.viewer._held)

    def test_a_held_picture_shows_when_the_lead_ends_on_its_own(self) -> None:
        # The stream goes quiet with a picture held back: when the lead
        # ends on its own, the window shows that newest picture, not the
        # one from before the turn (#240).
        self._hand()
        self.viewer._view_scale = (-0.2, 0.2)
        before = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*before)
        middle = self._picture_x()
        self.viewer.nudge(20, 0)
        for now in (0.9, 0.97, 1.04):
            self.clock = now
            self.viewer._frame_at = now
            self.viewer._show_rgb(*before)
        self.camera.at = (310, 100)
        self.clock = 1.2
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        held = self.viewer._held
        self.assertIsNotNone(held)
        self.clock = 10.0
        self.viewer._lead_tick()
        self.assertFalse(self.viewer._lead.leading())
        self.assertIs(self.viewer._picture, held)
        self.assertIsNone(self.viewer._held)
        # Shown where it is at once, not slid in from a press away (#243).
        self.assertEqual(self.viewer._lead.ahead(self.clock), (0.0, 0.0))
        self.assertAlmostEqual(self._picture_x(), middle, delta=1.5)

    def test_a_press_tells_the_lead_when_it_was_sent(self) -> None:
        # The camera turns it once free; the lead folds at the send (#233).
        self._hand()
        self.viewer._view_scale = (-0.2, 0.2)
        self.clock = 5.0
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer._free_at = 5.3
        calls = []
        real = self.viewer._lead.press

        def press(*args, **kwargs):
            calls.append((args, kwargs))
            return real(*args, **kwargs)

        self.viewer._lead.press = press
        self.viewer.nudge(20, 0)
        args, kwargs = calls[0]
        self.assertEqual(args[0], 5.3)
        self.assertEqual(args[4] if len(args) > 4 else kwargs.get("now"), 5.0)

    def test_a_press_is_not_led_without_a_scale_or_a_picture(self) -> None:
        self._hand()
        self.viewer._view_scale = None
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer.nudge(20, 0)
        self.assertFalse(self.viewer._lead.active())
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = -100.0
        self.viewer.nudge(20, 0)
        self.assertFalse(self.viewer._lead.active())

    def test_a_press_while_the_lead_waits_slides_at_once(self) -> None:
        # A lead waiting for the picture ticks every LEAD_IDLE_MS; a press
        # then must not wait for that slow tick to start its slide, or the
        # slide is drawn in one hop (#255 review).
        from mipc_local.app import LEAD_IDLE_MS, LEAD_TICK_MS

        self._hand()
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(20, 0)
        # The motor is done; the picture has not shown the turn yet.
        self.clock += 0.6
        self.queue = [item for item in self.queue if item[2] != self.viewer._lead_tick]
        self.viewer._lead_job = None
        self.viewer._lead_place()
        ticks = [when for when, _id, fn in self.queue if fn == self.viewer._lead_tick]
        self.assertEqual(ticks, [self.clock + LEAD_IDLE_MS / 1000])
        self.viewer.nudge(20, 0)
        ticks = [when for when, _id, fn in self.queue if fn == self.viewer._lead_tick]
        self.assertEqual(len(ticks), 1)
        self.assertLessEqual(ticks[0], self.clock + LEAD_TICK_MS / 1000 + 1e-9)

    def test_a_refused_press_shows_a_held_picture(self) -> None:
        # A press into a stop adds no move: if the lead has ended, the
        # picture held back while it turned is shown, as the tick shows it
        # (#267).
        self._hand()
        self.viewer._aim.at = (0, 100)
        self.camera.at = (0, 100)
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        held = self.viewer._picture.copy()
        self.viewer._held = held
        self.assertFalse(self.viewer._lead.leading())
        self.viewer.nudge(-20, 0)
        self.assertIsNone(self.viewer._held)
        self.assertIs(self.viewer._picture, held)

    def test_a_go_ends_the_lead(self) -> None:
        self._hand()
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer.nudge(20, 0)
        self.assertTrue(self.viewer._lead.active())
        self.viewer._spots = {1: (300, 100)}
        self.viewer.go_position(1)
        self.assertFalse(self.viewer._lead.active())

    def test_a_move_button_moves_on_press(self) -> None:
        from types import SimpleNamespace

        self._hand()
        button = ttk.Button(self.root)
        press = SimpleNamespace(num=1, widget=button)
        self.viewer._press_move(press, 1, 0)
        # The move goes out once Tk's own press is done.
        self.assertEqual(self.nudges(), 0)
        self.drain()
        self.assertEqual(self.nudges(), 1)
        # Tk's release then runs the command: that press moved already.
        self.viewer._release_move(press)
        self.viewer._move_command(1, 0)
        self.drain()
        self.assertEqual(self.nudges(), 1)
        # Space on the button runs the command alone: it moves.
        self.clock += 5
        self.viewer._move_command(1, 0)
        self.assertEqual(self.nudges(), 2)
        # A press let go off the button runs no command; the next Space
        # still moves.
        self.clock += 5
        self.viewer._press_move(press, 1, 0)
        self.viewer._release_move(press)
        self.drain()
        self.assertEqual(self.nudges(), 3)
        self.clock += 5
        self.viewer._move_command(1, 0)
        self.assertEqual(self.nudges(), 4)
        # Another mouse button, or a disabled button, does not move.
        self.viewer._press_move(SimpleNamespace(num=3, widget=button), 1, 0)
        button.state(["disabled"])
        self.viewer._press_move(press, 1, 0)
        self.assertEqual(self.nudges(), 4)

    def _held_button(self) -> tuple[ttk.Button, object]:
        from types import SimpleNamespace

        self._hand()
        button = ttk.Button(self.root)
        # Tk draws a button pressed while the mouse is down on it.
        button.state(["pressed"])
        return button, SimpleNamespace(num=1, widget=button)

    def test_a_move_button_held_down_keeps_moving(self) -> None:
        button, press = self._held_button()
        # No motor speed: every step goes out as it comes.
        self.viewer._speed = None
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.39)
        self.assertEqual(self.nudges(), 1)
        # Held: a step every HOLD_EVERY_MS after HOLD_START_MS.
        self.drain(limit=start + 0.4 + 0.08 * 5 + 0.001)
        self.assertEqual(self.nudges(), 7)
        button.state(["!pressed"])
        self.viewer._release_move(press)
        self.viewer._move_command(1, 0)
        self.drain(limit=start + 5)
        self.assertEqual(self.nudges(), 7)
        self.assertEqual(self.camera.at, (300 + 7 * self.viewer._step_size(), 100))

    def test_a_click_moves_once(self) -> None:
        button, press = self._held_button()
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.1)
        button.state(["!pressed"])
        self.viewer._release_move(press)
        self.viewer._move_command(1, 0)
        self.drain(limit=start + 5)
        self.assertEqual(self.nudges(), 1)

    def test_a_held_button_stops_when_the_pointer_leaves_it(self) -> None:
        # Tk takes "pressed" off the button when the pointer moves off it
        # with the mouse still down, and when a release goes elsewhere.
        button, press = self._held_button()
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.5)
        moved = self.nudges()
        # The press, and the hold's first piece at HOLD_START_MS.
        self.assertEqual(moved, 2)
        button.state(["!pressed"])
        self.drain(limit=start + 5)
        self.assertEqual(self.nudges(), moved)

    def test_a_held_button_keeps_the_camera_turning(self) -> None:
        # A Step every HOLD_EVERY_MS left the owner's camera stopping
        # between sends (#278): held, the queue is kept topped up, so the
        # camera never runs out of turning before the release, and has at
        # most HOLD_QUEUE_S left after it.
        from mipc_local.app import HOLD_PIECE_LEAST, HOLD_QUEUE_S, HOLD_SPEED_SHARE, HOLD_START_MS

        button, press = self._held_button()
        # A hold's short pieces turn at HOLD_SPEED_SHARE of a long move's
        # speed (#282).
        self.camera.speed = 70.0 * HOLD_SPEED_SHARE
        self.viewer._speed = (70.0, 30.0)
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        held = start + HOLD_START_MS / 1000
        self.drain(limit=held + 0.001)
        sends = []
        now = held
        while now < start + 3.0:
            now += 0.01
            before = len(self.camera.calls)
            self.drain(limit=now)
            self.clock = self.camera.clock = now
            if len(self.camera.calls) > before:
                sends.append(self.viewer._turn_left())
            # The camera's own queue, not the count's.
            self.assertGreater(self.camera.busy_until, now, f"ran out at {now - start:.2f}")
        button.state(["!pressed"])
        self.viewer._release_move(press)
        self.viewer._move_command(1, 0)
        sizes = [call[1] for call in self.camera.calls if call[0] == "nudge"][1:]
        self.assertTrue(all(size >= HOLD_PIECE_LEAST for size in sizes), sizes)
        # A piece rounds up to a whole step.
        step = 1 / self.camera.speed
        self.assertLessEqual(max(sends), HOLD_QUEUE_S + step + 1e-6)
        self.assertLessEqual(self.camera.busy_until - self.clock, HOLD_QUEUE_S + step + 1e-6)
        sent = sum(call[1] for call in self.camera.calls if call[0] == "nudge")
        self.drain(limit=start + 10)
        self.assertEqual(sum(call[1] for call in self.camera.calls if call[0] == "nudge"), sent)

    def _true_camera(self, flat: float, steep: float) -> Camera:
        """A camera that turns at its own speeds and stands still once its
        queue runs out, and a send that takes 0.106 s, running the window's
        timers meanwhile as _camera_call does (#279 review)."""
        case = self

        class TrueCamera(Camera):
            def nudge(self, x: int, y: int) -> None:
                sent = case.clock
                case.drain(limit=sent + 0.106)
                case.clock = self.clock = max(case.clock, sent + 0.106)
                arrive = sent + 0.05
                along = steep if abs(y) * 3 > abs(x) else flat
                if self.busy_until and arrive > self.busy_until:
                    self.idle.append((self.busy_until, arrive - self.busy_until))
                self.busy_until = max(arrive, self.busy_until) + math.hypot(x, y) / along
                self.calls.append(("nudge", x, y))
                self.queued_at_send.append(self.busy_until - case.clock)

        camera = TrueCamera(at=(350, 60), far=(100000, 100000))
        camera.idle = []
        camera.queued_at_send = []
        self.camera = camera
        self.viewer.session = camera
        # On this thread: the send itself runs the window's timers.
        self.viewer._camera_call = lambda fn: fn()
        self.viewer._aim.far = (100000, None)
        self.viewer._aim.at = (350, 60)
        return camera

    def _hold_on_true_camera(self, move: tuple[int, int], seconds: float) -> tuple[Camera, float, float]:
        """Hold a move button ``seconds`` on a camera whose held pieces
        turn at 0.87 of the stored (63, 28), as the owner's did: 61 and 63
        steps/s against a stored 70 (#282). Returns the camera, the press
        time and the release time."""
        self.queue.clear()
        button, press = self._held_button()
        # The first press is done before the hold starts: its first piece
        # fills an empty queue.
        self.viewer.move_step.set("Step 5")
        camera = self._true_camera(63.0 * 0.87, 28.0 * 0.87)
        self.viewer._speed = (63.0, 28.0)
        self.viewer._free_at = 0.0
        start = self.clock
        self.viewer._press_move(press, *move)
        now = start
        while now < start + seconds:
            now += 0.01
            self.drain(limit=now)
            self.clock = camera.clock = max(self.clock, now)
        button.state(["!pressed"])
        self.viewer._release_move(press)
        released = self.clock
        self.drain(limit=released + 5)
        return camera, start, released

    def test_a_long_hold_stops_as_soon_as_a_short_one(self) -> None:
        # Timed at the stored speed, the hold's queue grew as long as it
        # was held: 0.33 s of turning after 2.2 s, 0.60 s after 3.7 s on
        # the owner's camera (#282).
        stops = []
        for seconds in (2.0, 6.0):
            camera, _start, released = self._hold_on_true_camera((1, 0), seconds)
            stops.append(camera.busy_until - released)
        self.assertLess(max(stops), 0.4, stops)
        self.assertLess(abs(stops[1] - stops[0]), 0.1, stops)

    def test_a_held_buttons_lead_slides_at_the_holds_speed(self) -> None:
        # The lead slid the picture at the stored speed while the hold
        # turned at 0.87-0.90 of it: the picture ran ahead (#282). A single
        # press still turns at the stored speed.
        from mipc_local.app import HOLD_SPEED_SHARE

        button, press = self._held_button()
        self.camera.speed = 70.0 * HOLD_SPEED_SHARE
        self.viewer._speed = (70.0, 30.0)
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.1)
        first = self.viewer._lead.moves[0]
        self.assertAlmostEqual(first.seconds, first.size / 0.2 / 70.0, places=6)
        self.drain(limit=start + 0.6)
        last = self.viewer._lead.moves[-1]
        self.assertGreater(len(self.viewer._lead.moves), 1)
        self.assertAlmostEqual(last.seconds, last.size / 0.2 / (70.0 * HOLD_SPEED_SHARE), places=6)

    def test_a_held_tilt_or_line_keeps_the_camera_turning(self) -> None:
        # A tilt or a steep line turns at about 28 steps/s: a piece went out
        # only once the queue had all but run out, so the camera stopped
        # before every one (#279 review). Sends take their real time.
        from mipc_local.app import HOLD_PIECE_LEAST, HOLD_QUEUE_S, HOLD_REFILL_S, HOLD_START_MS

        for move in ((1, 0), (0, 1), (1, 1)):
            with self.subTest(move=move):
                camera, start, released = self._hold_on_true_camera(move, 3.0)
                held = [gap for at, gap in camera.idle if start + HOLD_START_MS / 1000 + 0.2 <= at < released]
                self.assertEqual(held, [])
                # Pieces of at least HOLD_PIECE_LEAST steps on an axis moved.
                for _, x, y in camera.calls[1:]:
                    self.assertGreaterEqual(max(abs(x), abs(y)), HOLD_PIECE_LEAST, (x, y))
                # It turned all the while: not a hold that sent nothing.
                along = (28.0 if move[1] else 63.0) * 0.87
                # Never more queued than HOLD_QUEUE_S, or the least piece on
                # top of HOLD_REFILL_S, and a step of rounding: pieces sized
                # at the pan's speed would queue a tilt twice that.
                most = max(HOLD_QUEUE_S, HOLD_REFILL_S + HOLD_PIECE_LEAST * math.hypot(*move) / along)
                self.assertLessEqual(max(camera.queued_at_send), most + 1.5 / along)
                turned = sum(math.hypot(x, y) for _, x, y in camera.calls)
                self.assertGreater(turned, 0.9 * along * (released - start - HOLD_START_MS / 1000))
                # Stopped about a quarter second after the release.
                self.assertLess(camera.busy_until - released, 0.4)

    def test_no_lead_leaves_no_steady_mark(self) -> None:
        # No picture scale, so no lead: the hold's mark would outlast it
        # and show the next single press's turning frames (#279 review).
        button, press = self._held_button()
        self.camera.speed = 70.0
        self.viewer._speed = (70.0, 30.0)
        self.viewer._view_scale = None
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.6)
        self.assertGreater(self.nudges(), 1)
        self.assertFalse(self.viewer._lead.steady)

    def test_a_step_is_not_a_held_piece(self) -> None:
        # A click after a hold, or a hold's first press, tells the lead: a
        # held diagonal's lead with no lead left ends for it, so it is led
        # as a click is. A held pan's lead keeps its held mark (#284
        # review).
        lead = self.viewer._lead
        lead.steady = True
        with mock.patch.object(lead, "click", wraps=lead.click) as click:
            self.viewer.step(1, 0)
        click.assert_called_once()
        self.assertTrue(lead.steady)

    def test_a_move_answered_late_is_led_from_its_answer(self) -> None:
        # The camera holds a move unturned until it answers (#274): the lead
        # times a hand move answered late from its answer (#287 review).
        test = self

        class Late(Camera):
            def nudge(self, x: int, y: int) -> None:
                test.clock += 2.0
                super().nudge(x, y)

        self.camera = Late()
        self.viewer.session = self.camera
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(30, 0)
        self.assertEqual(self.viewer._lead.moves[-1].start, 2.0)

    def test_a_move_is_not_given_up_while_its_send_is_out(self) -> None:
        # The camera answered a press 4.5 s late and turned it only then:
        # while the send is out, the lead keeps the press, past its timing
        # (#292).
        test = self
        kept = []

        class Slow(Camera):
            def nudge(self, x: int, y: int) -> None:
                lead = test.viewer._lead
                kept.append(lead.moves[-1] is lead._waiting)
                test.clock += 4.5
                kept.append(lead.ahead(test.clock) != (0.0, 0.0))
                super().nudge(x, y)

        self.camera = Slow()
        self.viewer.session = self.camera
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(30, 0)
        self.assertEqual(kept, [True, True])
        self.assertIsNone(self.viewer._lead._waiting)
        self.assertEqual(self.viewer._lead.moves[-1].start, 4.5)

    def test_a_move_answered_in_a_moment_keeps_its_timing(self) -> None:
        # Answered 0.3 s after the send: within LATE_ANSWER_S, timed from
        # the send, as most answers are (#287, #293 review).
        test = self

        class Moment(Camera):
            def nudge(self, x: int, y: int) -> None:
                test.clock += 0.3
                super().nudge(x, y)

        self.camera = Moment()
        self.viewer.session = self.camera
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(30, 0)
        self.assertEqual(self.viewer._lead.moves[-1].start, 0.0)

    def test_a_failed_send_ends_the_wait(self) -> None:
        # No answer: the send gives up at the PC's timeout and the lead is
        # over, not waiting still (#293 review).
        test = self

        class Mute(Camera):
            def nudge(self, x: int, y: int) -> None:
                test.clock += 8.0
                raise TimeoutError("timed out")

        self.camera = Mute()
        self.viewer.session = self.camera
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(30, 0)
        self.assertIsNone(self.viewer._lead._waiting)
        self.assertFalse(self.viewer._lead.active())

    def test_the_room_is_kept_at_rest_and_found_after_a_move(self) -> None:
        # A frame shown at rest is kept where it lies. A move's place is
        # foretold from its steps and found in the room once at rest: this
        # camera turns 1.2 times its steps (#288).
        self.camera = Camera(gain=1.2)
        self.viewer.session = self.camera
        self.viewer._view_scale = (-0.2, 0.2)
        # Long after any move: the first frame is a view at rest.
        self.clock = 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.assertEqual(self.viewer._room_at, (0.0, 0.0))
        self.viewer.nudge(30, 0)
        self.assertEqual(self.viewer._room_at, (6.0, 0.0))
        self.assertFalse(self.viewer._room_still)
        # At rest again: the lead is over and the camera quiet.
        self.viewer._lead.clear()
        self.clock += 5.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.assertEqual(self.viewer._room_at, (7.0, 0.0))
        self.assertTrue(self.viewer._room_still)

    def test_a_moved_picture_has_the_room_beside_it(self) -> None:
        # A press moves the picture ahead: on the side the new view comes
        # in, a strip under the picture, against its edge; none once the
        # lead is over (#288).
        self.viewer._view_scale = (-0.2, 0.2)
        # Long after any move: the first frame is a view at rest.
        self.clock = 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(30, 0)
        # Part way through the turn.
        self.clock += 0.05
        self.viewer._lead_place()
        x, _y = self.viewer._lead_offset()
        self.assertLess(x, 0)
        stage = self.viewer.stage
        self.assertEqual(stage.itemcget("fill_right", "state"), "normal")
        self.assertEqual(stage.itemcget("fill_left", "state"), "")
        centre_x, centre_y = stage.coords("picture")
        _left, _top, w, h, _crop = self.viewer._placed
        self.assertEqual(stage.coords("fill_right"), [centre_x - w // 2 + w, centre_y - h // 2])
        # As deep as the picture moved, to the next twentieth of it: not
        # into the bars beside it (#290 review).
        photo = self.viewer._fill_photos["right"]
        self.assertEqual(photo.height(), h)
        self.assertGreaterEqual(photo.width(), -x)
        self.assertLess(photo.width(), -x + math.ceil(0.05 * w))
        order = stage.find_all()
        self.assertLess(order.index(stage.find_withtag("fill_right")[0]), order.index(stage.find_withtag("picture")[0]))
        # The strip is the room kept at rest, where the picture moved from.
        self.assertEqual(self.viewer._fill_at, (0.0, 0.0))
        self.viewer._lead_stop()
        self.assertEqual(stage.itemcget("fill_right", "state"), "hidden")

    def test_a_view_that_turned_by_itself_starts_the_room_again(self) -> None:
        # The camera turned with no move sent (its own tracking): the frame
        # matches nothing where the room has it, and is not kept there
        # (#288).
        self.viewer._view_scale = (-0.2, 0.2)
        # Long after any move: the first frame is a view at rest.
        self.clock = 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(60, 0)
        self.viewer._lead.clear()
        self.clock += 5.0
        self.viewer._frame_at = self.clock
        before = self.camera.frame()
        self.viewer._show_rgb(*before)
        self.assertEqual(self.viewer._room_at, (12.0, 0.0))
        self.camera.at = (self.camera.at[0] + 200, self.camera.at[1])
        self.clock += 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.assertEqual(self.viewer._room_at, (0.0, 0.0))
        # The first view is gone from the room: the new one is kept there.
        self.assertIsNone(self.viewer._room.find(app_module.lead_thumb(*before), (0.0, 0.0)))

    def test_the_room_keeps_a_view_soon_after_a_move(self) -> None:
        # Kept once the motor is done and the lead is over, not after the
        # Go's settle: a press soon after finds a view kept to start from
        # (#288).
        self.viewer._view_scale = (-0.2, 0.2)
        # Long after any move: the first frame is a view at rest.
        self.clock = 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(30, 0)
        self.viewer._lead.clear()
        self.clock = max(self.clock, self.viewer._free_at) + 0.4
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.assertFalse(self.viewer._room_still)
        self.clock += 0.2
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.assertTrue(self.viewer._room_still)
        self.assertGreater(self.viewer._turned_until, app_module.time.monotonic())

    def test_a_lead_with_no_view_kept_has_the_edge_only(self) -> None:
        # A press before the last move's view was kept: no place to draw
        # the room from, so the picture's edge, not the last lead's room
        # (#290 review).
        self.viewer._view_scale = (-0.2, 0.2)
        self.clock = 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(30, 0)
        self.clock += 0.05
        self.viewer._lead_place()
        self.assertEqual(self.viewer._fill_at, (0.0, 0.0))
        # The lead ends, what it added still gliding out, and the next press
        # comes before the view was kept.
        self.viewer._lead._end(self.clock)
        self.assertTrue(self.viewer._lead.active())
        self.viewer.nudge(30, 0)
        self.clock += 0.05
        self.viewer._lead_place()
        self.assertEqual(self.viewer.stage.itemcget("fill_right", "state"), "normal")
        self.assertIsNone(self.viewer._fill_at)

    def test_a_press_that_ends_a_lead_begins_the_next_where_its_picture_lies(self) -> None:
        # The picture showed past the first press when the second goes out:
        # the lead begins again from it, and so does the room beside it
        # (#290 review).
        self.camera = Camera(gain=1.34)
        self.viewer.session = self.camera
        self.viewer._view_scale = (-0.2, 0.2)
        self.clock = 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(30, 0)
        self.clock += 0.05
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.assertGreater(self.viewer._lead.past, 0.0)
        started = self.viewer._lead.started
        self.viewer.nudge(30, 0)
        self.assertEqual(self.viewer._lead.started, started + 1)
        self.clock += 0.01
        self.viewer._lead_place()
        self.assertAlmostEqual(self.viewer._fill_at[0], 8.0, delta=0.6)

    def _new_ground(self, measured: bool) -> tuple[float, float] | None:
        """A press far onto ground not kept; the lead that led it saw its
        picture 72 px on, or did not. Where the view is kept."""
        self.viewer._view_scale = (-0.2, 0.2)
        self.clock = 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(300, 0)
        self.camera.at = (self.camera.at[0] + 60, self.camera.at[1])
        if measured:
            self.viewer._lead_room = (0.0, 0.0)
            self.viewer._lead._forget()
            self.viewer._lead.ended_shift = (-72.0, 0.0)
        else:
            self.viewer._lead.clear()
        self.clock += 30.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        return self.viewer._room_at

    def test_a_view_on_new_ground_is_kept_where_its_lead_saw_it(self) -> None:
        # Too far to find among the views kept: kept where the last lead's
        # picture showed it, not where the steps foretell (#290 review).
        self.assertEqual(self._new_ground(measured=True), (72.0, 0.0))

    def test_a_view_on_new_ground_foretold_only_starts_the_room_again(self) -> None:
        # Foretold from the steps alone, a press turning 0.8 to 1.3 times
        # them: the room starts again from it (#290 review).
        self.assertEqual(self._new_ground(measured=False), (0.0, 0.0))

    def test_a_move_takes_the_last_lead_s_place_before_it_goes(self) -> None:
        # The last lead's picture showed where the view is; a Go goes out
        # before the view was kept: the Go moves on from that place, and the
        # place is not taken again after it (#290 review).
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._room_at = (0.0, 0.0)
        self.viewer._lead_room = (0.0, 0.0)
        self.viewer._lead.ended_shift = (-6.0, 0.0)
        self.viewer._room_turn((50, 0))
        self.assertEqual(self.viewer._room_at, (16.0, 0.0))
        self.assertIsNone(self.viewer._lead.ended_shift)
        self.assertIsNone(self.viewer._room_measured)

    def test_a_press_into_a_stop_keeps_the_room(self) -> None:
        # The stop lets none of the press through: the view stays where it
        # was in the room (#290 review).
        self.camera.at = (0, 100)
        self.viewer._aim.far = (700, None)
        self.viewer._aim.at = (0, 100)
        self.viewer._view_scale = (-0.2, 0.2)
        self.clock = 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(-100, 0)
        self.assertEqual(self.viewer._room_at, (0.0, 0.0))

    def test_each_picture_drawn_gets_its_own_strip(self) -> None:
        # A picture drawn again, the turn not shown yet: its strip is made
        # for it, not taken over from the last (#290 review).
        self.viewer._view_scale = (-0.2, 0.2)
        self.clock = 1.0
        before = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*before)
        made = []
        real = self.viewer._room.strip
        self.viewer._room.strip = lambda *a: (made.append(1), real(*a))[1]
        self.viewer.nudge(30, 0)
        self.clock += 0.05
        self.viewer._lead_place()
        count = len(made)
        self.assertGreater(count, 0)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*before)
        self.assertGreater(len(made), count)

    def test_a_night_picture_starts_the_room_again(self) -> None:
        # The room is kept for one kind of picture: a grey night picture
        # beside a day room shows colours that are not there (#290 review).
        from PIL import Image

        self.viewer._view_scale = (-0.2, 0.2)
        self.clock = 1.0
        data, w, h = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(data, w, h)
        colour = Image.frombytes("RGB", (w, h), data)
        tinted = Image.merge("RGB", (colour.getchannel(0), colour.getchannel(1).point(lambda v: v // 2), colour.getchannel(2)))
        self.clock += 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(tinted.tobytes(), w, h)
        self.assertFalse(self.viewer._room_mode)
        grey = colour.convert("L").convert("RGB")
        cleared = []
        real = self.viewer._room.clear
        self.viewer._room.clear = lambda: (cleared.append(1), real())
        self.clock += 1.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(grey.tobytes(), w, h)
        self.assertTrue(self.viewer._room_mode)
        self.assertTrue(cleared)

    def test_a_zoomed_picture_has_the_room_beside_its_crop(self) -> None:
        # Zoomed in, the shown picture is a crop of the frame: the room
        # beside it starts at the crop's corner (#288).
        self.viewer._view_scale = (-0.2, 0.2)
        # Long after any move: the first frame is a view at rest.
        self.clock = 1.0
        self.viewer._zoom = 2.0
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer.nudge(30, 0)
        self.clock += 0.05
        self.viewer._lead_place()
        crop = self.viewer._placed[4]
        self.assertNotEqual(crop[:2], (0, 0))
        self.assertEqual(self.viewer._fill_at, (crop[0] * 96 / 320, crop[1] * 54 / 180))

    def test_a_held_button_shows_the_frames_as_they_come(self) -> None:
        # The camera's own frames are not held back while a button is held
        # (#278): the hold's sends mark the lead steady.
        button, press = self._held_button()
        self.camera.speed = 70.0
        self.viewer._speed = (70.0, 30.0)
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.1)
        self.assertFalse(self.viewer._lead.steady)
        self.drain(limit=start + 0.5)
        self.assertTrue(self.viewer._lead.steady)

    def test_a_quick_second_press_holds_once(self) -> None:
        button, press = self._held_button()
        self.viewer._speed = None
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.45)
        self.assertEqual(self.nudges(), 2)
        button.state(["!pressed"])
        self.viewer._release_move(press)
        self.viewer._move_command(1, 0)
        self.drain(limit=start + 0.45)
        # Pressed again before the next step of the first hold was due.
        self.clock = start + 0.46
        button.state(["pressed"])
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.85)
        self.assertEqual(self.nudges(), 3)

    def test_a_held_button_does_not_run_far_ahead_of_the_camera(self) -> None:
        # On the owner's camera a step turns in its own time: held down,
        # the presses wait behind HAND_AHEAD_S of turning (#193), so the
        # camera stops soon after the release.
        button, press = self._held_button()
        self.camera.speed = 70.0
        self.viewer._speed = (70.0, 30.0)
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 3.0)
        button.state(["!pressed"])
        self.viewer._release_move(press)
        self.viewer._move_command(1, 0)
        sent = sum(call[1] for call in self.camera.calls if call[0] == "nudge")
        # Never more than HAND_AHEAD_S of turning and two waiting presses
        # past what the motor has turned by the release.
        turned = 70.0 * (3.0 - 0.0)
        self.assertLessEqual(sent, turned + 70.0 * 0.4 + 2 * self.viewer._step_size() + 1)
        self.drain(limit=start + 10)
        after = sum(call[1] for call in self.camera.calls if call[0] == "nudge")
        # The release drops the hold's waiting presses: nothing more goes
        # out, at any Step (#257 review).
        self.assertEqual(after, sent)
        self.assertEqual(self.viewer._hand_more, (0, 0))

    def test_quick_clicks_all_go_out(self) -> None:
        # A click is not a hold: presses waiting behind the camera go out.
        button, press = self._held_button()
        self.camera.speed = 70.0
        self.viewer._speed = (70.0, 30.0)
        start = self.clock
        for k in range(4):
            self.drain(limit=start + 0.1 * k)
            self.clock = start + 0.1 * k
            button.state(["pressed"])
            self.viewer._press_move(press, 1, 0)
            self.drain(limit=self.clock + 0.05)
            button.state(["!pressed"])
            self.viewer._release_move(press)
            self.viewer._move_command(1, 0)
        self.drain(limit=start + 10)
        sent = sum(call[1] for call in self.camera.calls if call[0] == "nudge")
        self.assertEqual(sent, 4 * self.viewer._step_size())

    def test_a_go_ends_a_hold(self) -> None:
        button, press = self._held_button()
        self.viewer._speed = None
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.5)
        self.assertIsNotNone(self.viewer._hold_job)
        self.viewer._spots = {1: (self.camera.at[0], self.camera.at[1])}
        self.viewer.go_position(1)
        self.assertIsNone(self.viewer._hold_job)

    def test_a_hold_stops_once_the_press_is_forgotten(self) -> None:
        # The button still drawn pressed, but its press already let go of.
        button, press = self._held_button()
        self.viewer._speed = None
        start = self.clock
        self.viewer._press_move(press, 1, 0)
        self.drain(limit=start + 0.5)
        moved = self.nudges()
        self.viewer._forget_press()
        self.drain(limit=start + 2.0)
        self.assertEqual(self.nudges(), moved)

    def _led_by(self, step: tuple[int, int]) -> float:
        """The picture's shift right after a press, in shown pixels."""
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        middle = self._picture_x()
        self.viewer.nudge(*step)
        self.clock += 2.0
        self.viewer._lead_place()
        return self._picture_x() - middle

    def test_the_lead_is_the_shown_size_of_the_turn(self) -> None:
        self._hand()
        led = self._led_by((20, 0))
        shown_w = self.viewer._placed[2]
        # 20 steps of 0.2 thumbnail px each, the thumbnail 96 px across
        # the shown picture: the picture moves left by that.
        self.assertAlmostEqual(led, -20 * 0.2 * shown_w / 96, delta=1.0)

    def test_a_zoomed_picture_is_led_by_the_zoomed_size(self) -> None:
        self._hand()
        self.viewer._zoom = 2.0
        led = self._led_by((20, 0))
        # Twice the 1x lead: the same turn on a picture shown twice as big.
        shown_w = self.viewer._placed[2]
        self.assertAlmostEqual(led, -20 * 0.2 * shown_w * 2 / 96, delta=1.0)

    def test_a_press_into_a_stop_is_led_only_as_far_as_the_stop(self) -> None:
        self._hand()
        self.viewer._aim.at = (5, 100)
        self.camera.at = (5, 100)
        led = self._led_by((-20, 0))
        self.assertAlmostEqual(led, 5 * 0.2 * self.viewer._placed[2] / 96, delta=1.0)
        self.viewer._lead_stop()
        self.viewer._aim.at = (0, 100)
        self.viewer.nudge(-20, 0)
        self.assertFalse(self.viewer._lead.active())

    def test_a_lead_ended_after_the_window_closed_draws_nothing(self) -> None:
        # A send that fails because the window closed ends the lead
        # (#212 review): the stage is gone by then.
        self._hand()
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer.nudge(20, 0)
        self.viewer._destroyed = True
        self.root.destroy()
        self.viewer._lead_stop()
        self.assertFalse(self.viewer._lead.active())

    def test_no_motion_box_while_leading_and_zones_end_the_lead(self) -> None:
        self._hand()
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._show_rgb(*self.camera.frame())
        self.viewer._motion_box = (0, 0, 100, 100)
        self.viewer._draw()
        self.assertTrue(self.viewer.stage.find_withtag("pic"))
        self.viewer.nudge(20, 0)
        self.viewer._draw()
        # The box would sit where the camera's picture is, not the shown one.
        self.assertFalse(self.viewer.stage.find_withtag("pic"))
        self.viewer.edit_zones.set(True)
        self.viewer._apply_zone_edit()
        self.assertFalse(self.viewer._lead.active())

    def test_stopping_watch_ends_the_lead(self) -> None:
        self._hand()
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._frame_at = self.clock
        self.viewer._last_frame = self.camera.frame()
        self.viewer.nudge(20, 0)
        self.assertTrue(self.viewer._lead.active())
        self.viewer._stop_watch()
        self.assertFalse(self.viewer._lead.active())

    def test_a_held_key_stops_soon_after_release(self) -> None:
        self._hand()
        for _ in range(30):
            self.viewer.nudge(10, 0)
        self.drain()
        # 0.19 s a press: three go out before 0.4 s is queued, two wait,
        # and the other 25 repeats are not piled up behind them.
        self.assertEqual(self.camera.at, (350, 100))
        self.assertEqual(self.viewer._aim.at, self.camera.at)

    def test_a_press_during_a_send_waits_for_it(self) -> None:
        self._hand()
        sent = self.camera.nudge

        def slow(x, y):
            # The window takes a press while the camera call runs.
            if not self.camera.calls:
                self.viewer.nudge(-10, 0)
            sent(x, y)

        self.camera.nudge = slow
        self.viewer.nudge(0, 10)
        self.drain()
        self.assertEqual(self.camera.at, (290, 110))
        self.assertEqual(self.viewer._aim.at, (290, 110))

    def test_a_go_drops_presses_still_waiting(self) -> None:
        self._hand()
        for _ in range(3):
            self.viewer.nudge(0, 10)
        self.viewer._spots = {1: (200, 100)}
        self.viewer.go_position(1)
        self.drain()
        self.assertEqual(self.camera.at, (200, 100))
        self.assertTrue(self.viewer.status.get().startswith("At position 1"), self.viewer.status.get())

    def test_waiting_presses_never_reach_another_camera(self) -> None:
        self._hand()
        for _ in range(3):
            self.viewer.nudge(0, 10)
        other = Camera()
        self.viewer.session = other
        self.drain()
        self.assertEqual(other.calls, [])

    def test_something_else_moving_does_not_end_a_step_early(self) -> None:
        # A person crosses the room while the picture still lags the turn
        # (#194 review): the step waits for its own shift, so the view
        # is matched without a correction.
        self.camera = LagCamera(at=(300, 140), lag=2.0, speed=28.7)
        self.viewer.session = self.camera
        self.viewer._view_scale = (-0.2, 0.2)
        self.viewer._aim.far = (700, 200)
        self.viewer._aim.at = (300, 140)
        self.viewer._speed = (54.0, 28.7)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.store_position(1)
        self.camera.at = (300, 100)
        self.camera.history = [(-100.0, (300, 100))]
        self.viewer._aim.at = (300, 100)
        self.viewer._last_frame = self.camera.frame()
        real = self.camera.motion
        self.camera.motion = lambda: 60 if self.camera.clock < 0.3 else real()
        self.viewer.go_position(1)
        self.drain(until=lambda: self.viewer._route is None)
        self.assertEqual(self.camera.at, (300, 140))
        self.assertEqual(self.nudges(), 1)

    def test_a_real_step_with_junk_across_the_axis_counts(self) -> None:
        # 18:05, 5th step up (#205): a plain view matched loosely, the tilt
        # like the sweep's own steps, the pan shift junk. The recording
        # shows a full step; dropping it ends the sweep a step early.
        self._plain_below(60)
        loose = self.viewer._shift_from

        def junk_across(before):
            found = loose(before)
            if found is None or self.camera.at[1] >= 60 or found[2] < 0.7 * found[3]:
                return found
            return 38, found[1], found[2], found[3]

        self.viewer._shift_from = junk_across
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain(limit=5000)
        self._calibrated_right()

    def _ceiling_above(self, height: int) -> None:
        """Above ``height`` the camera looks at a plain ceiling: a pan
        there changes a fifth of the picture and matches as junk (#205)."""
        motion = self.camera.motion
        last = {"pan": False}
        turn = self.camera.nudge

        def nudge(x, y):
            last["pan"] = x != 0 and y == 0
            turn(x, y)

        self.camera.nudge = nudge
        self.camera.motion = (
            lambda: min(motion(), 20) if last["pan"] and self.camera.at[1] > height else motion()
        )
        real = self.viewer._shift_from

        def plain(before):
            found = real(before)
            if found is None or not last["pan"] or self.camera.at[1] <= height:
                return found
            return 3, 3, 36.0, 37.5

        self.viewer._shift_from = plain

    def test_the_stops_are_sought_where_the_positions_look(self) -> None:
        # A plain ceiling from tilt 50 up: there both pan steps read as no
        # move, and Calibrate failed (#205). The stored positions look at
        # the room.
        self._ceiling_above(50)
        self.viewer._last_frame = self.camera.frame()
        self.viewer._frame_at = self.clock
        self.viewer.measure_range()
        self.drain(limit=5000)
        self.assertNotIn("Range measured", self.viewer.status.get())
        self.viewer._spots = {1: (100, 30), 2: (300, 45), 3: (500, 40)}
        self.viewer.measure_range()
        self.drain(limit=5000)
        self._calibrated_right()
        self.assertLessEqual(abs(self.viewer._aim.far[0] - 700), 20)
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        # The highest of them: low down is the desk (#206 review).
        self.assertIn("seek_left step=(-40, 0) aim=None pos=[None, 45]", log)
        # Home is at the same height.
        self.assertEqual(self.camera.at[1], 45)

    def test_find_corner_raises_to_where_the_positions_look(self) -> None:
        from mipc_local.aim import HOME_RAISE

        self.viewer._spots = {1: (100, 30), 2: (300, 40)}
        self.viewer._aim.far = (700, 200)
        self.corner()
        self.assertEqual(self.viewer._aim.at, (0, 40))
        self.assertEqual(self.camera.at, (0, 40))
        self.viewer._spots = {}
        self.viewer._aim.far = None
        self.corner()
        self.assertEqual(self.camera.at, (0, HOME_RAISE))

    def test_noise_at_a_plain_stop_is_not_a_step(self) -> None:
        # Noise on a plain view at the stop (#194 review): the tilt shift
        # happens to agree with the sweep, with a random pan shift, but
        # the match is barely better than no shift: the reviewer's noise
        # never matched better than 0.908 of it.
        for off_axis, share in ((23, 0.92), (0, 0.95)):
            with self.subTest(off_axis=off_axis, share=share):
                # A fresh window and camera for each kind of noise.
                self.tearDown()
                self.setUp()
                self._plain_below(60)
                real = self.viewer._shift_from

                def noisy(before, real=real, off_axis=off_axis, share=share):
                    found = real(before)
                    route = self.viewer._route
                    # At the bottom stop, where noise matches as it may.
                    if found is None or self.camera.at[1] > 0 or not route.get("shifts"):
                        return found
                    shifts = sorted(route["shifts"])
                    still = found[3] + 10
                    return off_axis, shifts[len(shifts) // 2], share * still, still

                self.viewer._shift_from = noisy
                self.viewer._last_frame = self.camera.frame()
                self.viewer._frame_at = self.clock
                self.viewer.measure_range()
                self.drain(limit=5000)
                self._calibrated_right()

    def test_presses_for_the_old_camera_stay_with_it(self) -> None:
        self._hand()
        for _ in range(3):
            self.viewer.nudge(0, 10)
        other = Camera(at=(300, 100))
        self.viewer.session = other
        self.viewer._load_positions()
        self.viewer._aim.at = (300, 100)
        self.viewer.nudge(0, 10)
        self.drain()
        self.assertEqual(other.calls, [("nudge", 0, 10)])

    def test_store_waits_for_a_turn_still_running(self) -> None:
        self._hand()
        self.viewer.nudge(0, 10)
        self.viewer.store_position(2)
        self.assertNotIn(2, self.viewer._spots)
        self.clock += 1.0
        self.viewer.store_position(2)
        self.assertEqual(self.viewer._spots[2], (300, 110))

    def test_store_waits_for_presses_still_waiting(self) -> None:
        self._hand()
        for _ in range(3):
            self.viewer.nudge(0, 10)
        self.viewer.store_position(2)
        self.assertNotIn(2, self.viewer._spots)
        self.drain()
        # The last press is sent; its turn ends a moment later.
        self.clock += 1.0
        self.viewer.store_position(2)
        self.assertEqual(self.viewer._spots[2], (300, 130))
        log = (self.file.parent / "moves.log").read_text(encoding="utf-8")
        self.assertIn("stored position 2 at (300, 130)", log)


if __name__ == "__main__":
    unittest.main()
