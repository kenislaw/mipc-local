import random
import unittest

from mipc_local.play import MOTION_MARK, MotionMeter, motion_peak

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
        for step, frame in enumerate(frames):
            self.assertLess(meter.read(frame, step * 0.1, WIDTH, HEIGHT), MOTION_MARK)


if __name__ == "__main__":
    unittest.main()
