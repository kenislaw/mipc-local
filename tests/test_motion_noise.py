import random
import unittest
from unittest import mock

from mipc_local.play import (
    MOTION_MARK,
    SHARE_MARK,
    MotionMeter,
    _blocks,
    changed_share,
    motion_peak,
)

WIDTH, HEIGHT = 320, 192


def room(seed: int, light: float = 1.0) -> bytearray:
    """A textured still room, with fresh sensor noise for each seed."""
    noise = random.Random(seed)
    raw = bytearray(WIDTH * HEIGHT * 3)
    for y in range(HEIGHT):
        for x in range(WIDTH):
            base = 60 + (x * 7 + y * 3) % 90
            value = base * light + noise.randint(-12, 12)
            index = (y * WIDTH + x) * 3
            raw[index:index + 3] = bytes([max(0, min(255, int(value)))]) * 3
    return raw


def paint(raw: bytearray, x0: int, y0: int, w: int, h: int, value: int) -> bytes:
    out = bytearray(raw)
    for y in range(y0, y0 + h):
        start = (y * WIDTH + x0) * 3
        out[start:start + w * 3] = bytes([value]) * (w * 3)
    return bytes(out)


class MotionNoiseTests(unittest.TestCase):
    """What is not motion, and what still is (#149)."""

    def test_sensor_noise_is_still(self) -> None:
        percent, box = motion_peak(bytes(room(1)), bytes(room(2)), WIDTH, HEIGHT)
        self.assertLess(percent, MOTION_MARK)
        self.assertIsNone(box)

    def test_a_clock_digit_is_still(self) -> None:
        # The clock's seconds digits: a white 2-cell change at the top.
        before = paint(room(1), 16, 16, 24, 16, 20)
        after = paint(room(1), 16, 16, 24, 16, 240)
        percent, box = motion_peak(before, after, WIDTH, HEIGHT)
        self.assertLess(percent, MOTION_MARK)
        self.assertIsNone(box)

    def test_the_clock_rolling_over_is_still(self) -> None:
        # Minutes and seconds change together: four cells in one row.
        before = paint(room(1), 16, 16, 64, 16, 20)
        after = paint(room(1), 16, 16, 64, 16, 240)
        percent, box = motion_peak(before, after, WIDTH, HEIGHT)
        self.assertLess(percent, MOTION_MARK)
        self.assertIsNone(box)

    def test_a_slight_light_change_is_still(self) -> None:
        percent, _box = motion_peak(
            bytes(room(1)), bytes(room(2, light=1.15)), WIDTH, HEIGHT
        )
        self.assertLess(percent, MOTION_MARK)

    def test_a_person_is_motion(self) -> None:
        before = bytes(room(1))
        after = paint(room(2), 96, 48, 48, 96, 30)
        percent, box = motion_peak(before, after, WIDTH, HEIGHT)
        self.assertGreaterEqual(percent, MOTION_MARK)
        self.assertEqual(box, (96, 48, 144, 144))

    def test_a_light_switched_on_still_counts(self) -> None:
        # Far beyond the gain allowance: the room doubled in brightness.
        percent, _box = motion_peak(
            bytes(room(1)), bytes(room(2, light=2.0)), WIDTH, HEIGHT
        )
        self.assertGreaterEqual(percent, MOTION_MARK)

    def test_the_meter_reuses_its_reference(self) -> None:
        meter = MotionMeter()
        frames = [bytes(room(seed)) for seed in range(4)]
        made: list[int] = []
        from PIL import Image

        original = Image.frombytes

        def counted(*args, **kwargs):
            made.append(1)
            return original(*args, **kwargs)

        with mock.patch.object(Image, "frombytes", counted):
            for step, frame in enumerate(frames):
                self.assertLess(
                    meter.read(frame, step * 0.1, WIDTH, HEIGHT), MOTION_MARK
                )
        # Each frame averaged once; the reference never again.
        self.assertEqual(len(made), len(frames))

    def test_scattered_cells_and_a_clock_plus_one_cell_are_still(self) -> None:
        base = room(1)
        after = paint(base, 16, 16, 64, 16, 240)
        after = paint(bytearray(after), 288, 160, 16, 16, 250)
        percent, box = motion_peak(bytes(base), after, WIDTH, HEIGHT)
        self.assertLess(percent, MOTION_MARK)
        self.assertIsNone(box)
        # Two cells touching at a corner: a group, but too small.
        two = paint(base, 96, 48, 16, 16, 250)
        two = paint(bytearray(two), 112, 64, 16, 16, 250)
        self.assertLess(motion_peak(bytes(base), two, WIDTH, HEIGHT)[0], MOTION_MARK)

    def test_a_faint_person_is_motion(self) -> None:
        # About 6% darker over a person's size: under the old mark of 8.
        base = room(1, light=1.0)
        before = paint(base, 96, 48, 48, 96, 120)
        after = paint(base, 96, 48, 48, 96, 105)
        percent, box = motion_peak(before, after, WIDTH, HEIGHT)
        self.assertGreaterEqual(percent, MOTION_MARK)
        self.assertLess(percent, 8)
        self.assertIsNotNone(box)

    def test_the_percent_is_what_three_cells_reach(self) -> None:
        base = room(1)
        before = paint(base, 96, 48, 48, 48, 100)
        after = bytearray(before)
        # One cell changes a lot, the rest of the group a little.
        after = paint(after, 96, 48, 48, 48, 115)
        after = paint(bytearray(after), 96, 48, 16, 16, 250)
        percent, _box = motion_peak(before, after, WIDTH, HEIGHT)
        self.assertLess(percent, 20)
        self.assertGreaterEqual(percent, MOTION_MARK)

    def test_a_lit_area_in_a_dark_picture_is_still(self) -> None:
        # Mostly black, one lit window: the same picture twice.
        dark = paint(bytearray(WIDTH * HEIGHT * 3), 200, 40, 64, 64, 200)
        percent, box = motion_peak(dark, bytes(dark), WIDTH, HEIGHT)
        self.assertEqual((percent, box), (0, None))
        # A one-level step of a near-black median changes nothing either.
        lifted = paint(bytearray(bytes([1]) * (WIDTH * HEIGHT * 3)), 200, 40, 64, 64, 200)
        self.assertLess(motion_peak(dark, lifted, WIDTH, HEIGHT)[0], MOTION_MARK)

    def flat(self, level: int, area: int) -> bytes:
        """A plain room at ``level`` with one 64 px area at ``area``."""
        return paint(bytearray(bytes([level]) * (WIDTH * HEIGHT * 3)), 200, 40, 64, 64, area)

    def test_a_dim_room_with_a_clipped_light_is_still(self) -> None:
        # The room steps one grey level; a lamp clipped white does not.
        for level in (16, 17, 20):
            percent, box = motion_peak(
                self.flat(level, 255), self.flat(level + 1, 255), WIDTH, HEIGHT
            )
            self.assertLess(percent, MOTION_MARK, level)
            self.assertIsNone(box, level)

    def test_an_exposure_step_lifting_a_bright_area_to_white_is_still(self) -> None:
        for level in (24, 60, 100):
            for area in (225, 235, 245):
                before = self.flat(level, area)
                after = self.flat(round(level * 1.12), min(255, round(area * 1.12)))
                percent, box = motion_peak(before, after, WIDTH, HEIGHT)
                self.assertLess(percent, MOTION_MARK, (level, area))
                self.assertIsNone(box, (level, area))
                # Exposure down: the same, the other way.
                percent, box = motion_peak(after, before, WIDTH, HEIGHT)
                self.assertLess(percent, MOTION_MARK, (level, area))

    def test_a_very_dark_room_stepping_one_level_is_still(self) -> None:
        # Under the floor no gain is taken out: a bright area that stays
        # put does not turn the step into motion.
        for level in (8, 12, 15):
            percent, box = motion_peak(
                self.flat(level, 220), self.flat(level + 1, 220), WIDTH, HEIGHT
            )
            self.assertLess(percent, MOTION_MARK, level)
            self.assertIsNone(box, level)

    def test_an_exposure_step_of_a_dim_room_is_still(self) -> None:
        # The whole picture, bright area too, 12% brighter: an exposure
        # step. Dim rooms over the floor still take it out.
        for level in (18, 24, 30):
            before = self.flat(level, 180)
            after = self.flat(round(level * 1.12), round(180 * 1.12))
            percent, box = motion_peak(before, after, WIDTH, HEIGHT)
            self.assertLess(percent, MOTION_MARK, level)
            self.assertIsNone(box, level)

    def test_a_large_thing_does_not_move_the_whole_picture(self) -> None:
        # A bright thing over 45% of the picture: with the mean as the
        # gain the rest of the room would read as changed too.
        before = paint(bytearray(bytes([100]) * (WIDTH * HEIGHT * 3)), 0, 0, 144, HEIGHT, 100)
        after = paint(bytearray(before), 0, 0, 144, HEIGHT, 140)
        percent, box = motion_peak(before, after, WIDTH, HEIGHT)
        self.assertGreaterEqual(percent, MOTION_MARK)
        self.assertEqual(box, (0, 0, 144, HEIGHT))

    def test_cells_touching_at_corners_are_one_thing(self) -> None:
        base = room(1)
        after = bytearray(base)
        for step in range(3):
            after = bytearray(paint(after, 96 + 16 * step, 48 + 16 * step, 16, 16, 250))
        percent, box = motion_peak(bytes(base), bytes(after), WIDTH, HEIGHT)
        self.assertGreaterEqual(percent, MOTION_MARK)
        self.assertEqual(box, (96, 48, 144, 96))

    def test_blocks_are_eight_pixels(self) -> None:
        self.assertEqual(_blocks(bytes(room(1)), WIDTH, HEIGHT).size, (40, 24))

    def test_the_move_share_keeps_its_own_mark(self) -> None:
        # A whole-picture change of about 6%: motion cells, not a move.
        base = room(1)
        before = paint(base, 0, 0, WIDTH, HEIGHT, 120)
        after = paint(base, 0, 0, WIDTH, HEIGHT, 105)
        self.assertEqual(SHARE_MARK, 8)
        self.assertEqual(changed_share(before, after, WIDTH, HEIGHT), 0)



class FootageMeterTests(unittest.TestCase):
    def test_footage_review_measures_with_the_size(self) -> None:
        import tempfile
        import tkinter as tk
        from pathlib import Path

        from mipc_local.review import FootageWindow

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as folder:
                window = FootageWindow(root, session=None, folder=Path(folder))
                payload = bytes(32 * 18 * 3)
                with mock.patch.object(window._motion, "read", return_value=0) as read:
                    window._draw_frame(payload, 32, 18)
                read.assert_called_once_with(payload, mock.ANY, 32, 18)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
