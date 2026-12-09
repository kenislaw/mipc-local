"""What each frame costs the window (#197)."""

import random
import tempfile
import tkinter as tk
import unittest
from pathlib import Path

from PIL import Image

from mipc_local.app import Viewer
from mipc_local.play import MotionMeter


def _frame(value: int, width: int = 320, height: int = 180) -> bytes:
    return bytes([value]) * (width * height * 3)


class FrameDrawTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.viewer = Viewer(self.root, config_file=Path(self.folder.name) / "config.json")

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def test_one_picture_item_shows_each_new_frame(self) -> None:
        stage = self.viewer.stage
        self.viewer._present(Image.new("RGB", (1280, 720), (10, 20, 30)))
        photo = self.viewer._photo
        item = stage.find_withtag("picture")
        self.viewer._present(Image.new("RGB", (1280, 720), (200, 100, 50)))
        # Pasted into the same image and item, not new ones each frame.
        self.assertIs(self.viewer._photo, photo)
        self.assertEqual(stage.find_withtag("picture"), item)
        self.assertEqual(len(item), 1)
        self.assertEqual(tuple(photo._PhotoImage__photo.get(5, 5)), (200, 100, 50))

    def test_a_new_size_gets_a_new_picture(self) -> None:
        self.viewer._present(Image.new("RGB", (1280, 720)))
        photo = self.viewer._photo
        self.viewer._zoom = 2.0
        self.viewer._present(Image.new("RGB", (640, 480)))
        self.assertIsNot(self.viewer._photo, photo)
        self.assertEqual(len(self.viewer.stage.find_withtag("picture")), 1)

    def test_the_motion_box_goes_with_its_frame(self) -> None:
        stage = self.viewer.stage
        self.viewer._frame_size = (1280, 720)
        self.viewer._motion_box = (0, 0, 160, 160)
        self.viewer._present(Image.new("RGB", (1280, 720)))
        self.assertTrue(stage.find_withtag("pic"))
        self.viewer._motion_box = None
        self.viewer._present(Image.new("RGB", (1280, 720)))
        self.assertFalse(stage.find_withtag("pic"))
        self.assertEqual(len(stage.find_withtag("picture")), 1)

    def test_the_browser_gets_the_frame_without_a_copy_per_frame(self) -> None:
        image = Image.new("RGB", (1920, 1080), (90, 90, 90))
        self.viewer._present(image)
        self.assertIs(self.viewer._web_raw, image)
        data = self.viewer.web_jpeg()
        self.assertTrue(data.startswith(b"\xff\xd8"))
        # The JPEG is made from a copy: the window's frame is not shrunk.
        self.assertEqual(image.size, (1920, 1080))
        self.assertEqual(self.viewer._picture.size, (1920, 1080))


class BrightenTests(unittest.TestCase):
    def test_a_dark_flat_picture_is_stretched(self) -> None:
        from mipc_local.app import brighten_picture

        # A night picture: levels 20 to 120 of 255.
        image = Image.linear_gradient("L").resize((320, 180)).point(
            lambda v: 20 + v * 100 // 255
        ).convert("RGB")
        out = brighten_picture(image).convert("L")
        low, high = out.getextrema()
        # Spread up to white; nothing shown darker than it was.
        self.assertEqual(low, 20)
        self.assertGreaterEqual(high, 250)

    def test_the_white_timestamp_does_not_stop_it(self) -> None:
        from PIL import ImageDraw

        from mipc_local.app import brighten_picture

        # The camera's date in white, a sliver of a dim picture.
        image = Image.linear_gradient("L").resize((1280, 720)).point(
            lambda v: 20 + v * 100 // 255
        ).convert("RGB")
        ImageDraw.Draw(image).rectangle((8, 8, 168, 24), fill=(255, 255, 255))
        out = brighten_picture(image)
        self.assertIsNot(out, image)
        self.assertGreater(out.getpixel((640, 700))[0], image.getpixel((640, 700))[0] + 50)

    def test_the_stretch_is_at_most_three_times(self) -> None:
        from mipc_local.app import BRIGHTEN_MAX, brighten_picture

        # Levels 20 to 40: 12.75 times would lift the noise with it.
        image = Image.linear_gradient("L").resize((320, 180)).point(
            lambda v: 20 + v * 20 // 255
        ).convert("RGB")
        out = brighten_picture(image).convert("L")
        low, high = out.getextrema()
        # 20 levels three times over, starting where 20 sits in 0..235:
        # a dark picture stays dark, not grey (#202 review).
        self.assertEqual(low, 20)
        self.assertAlmostEqual(high, (255 - 20 * BRIGHTEN_MAX) * 20 / 235 + 20 * BRIGHTEN_MAX, delta=3)
        self.assertLess(high, 128)

    def test_no_level_is_shown_darker(self) -> None:
        from mipc_local.app import brighten_picture

        # The day picture: levels 28 to 231 (#202 review: 78 % darker).
        day = Image.linear_gradient("L").resize((320, 180)).point(
            lambda v: 28 + v * 203 // 255
        )
        out = brighten_picture(day.convert("RGB")).convert("L")
        darker = sum(a < b for a, b in zip(out.tobytes(), day.tobytes()))
        self.assertEqual(darker, 0)
        # A bright, flat picture (fog) stays bright.
        fog = Image.linear_gradient("L").resize((320, 180)).point(lambda v: 150 + v * 50 // 255)
        self.assertGreaterEqual(min(brighten_picture(fog.convert("RGB")).convert("L").getextrema()), 150)

    def test_no_cliff_at_the_gates(self) -> None:
        from mipc_local.app import stretch_levels

        def shown(low, high):
            ramp = Image.linear_gradient("L").resize((256, 64)).point(
                lambda v: low + v * (high - low) // 255
            ).convert("RGB")
            return stretch_levels(ramp, low, high).convert("L").getextrema()[1]

        # One level more span, or a stretch just past the gain gate, moves
        # the picture by a few levels, not dozens.
        self.assertLessEqual(abs(shown(20, 29) - shown(20, 28)), 4)
        self.assertLessEqual(abs(shown(12, 244) - shown(12, 243)), 2)

    def test_a_bright_thing_coming_in_does_not_pump_the_picture(self) -> None:
        from PIL import ImageDraw

        from mipc_local.app import Brightener, brighten_picture

        base = Image.linear_gradient("L").resize((1280, 720)).point(
            lambda v: 20 + v * 60 // 255
        ).convert("RGB")
        frames = []
        for n in range(8):
            frame = base.copy()
            ImageDraw.Draw(frame).rectangle((600, 300, 600 + 12 * n, 300 + 12 * n), fill=(255, 255, 255))
            frames.append(frame)

        def rest_mean(image):
            return sum(image.crop((0, 0, 500, 720)).convert("L").tobytes()) / (500 * 720)

        smooth = Brightener()
        steady = [rest_mean(smooth.apply(f, n / 15)) for n, f in enumerate(frames)]
        jumpy = [rest_mean(brighten_picture(f)) for f in frames]
        biggest = max(abs(a - b) for a, b in zip(steady, steady[1:]))
        self.assertLess(biggest, max(abs(a - b) for a, b in zip(jumpy, jumpy[1:])) / 2)
        self.assertLess(biggest, 12)

    def test_full_and_plain_pictures_are_left_alone(self) -> None:
        from mipc_local.app import brighten_picture

        full = Image.linear_gradient("L").resize((320, 180)).convert("RGB")
        self.assertIs(brighten_picture(full), full)
        wall = Image.new("RGB", (320, 180), (90, 92, 95))
        self.assertIs(brighten_picture(wall), wall)


class BrightenViewerTests(FrameDrawTests):
    def test_the_screen_is_brightened_but_not_the_meter(self) -> None:
        dark = Image.linear_gradient("L").resize((1280, 720)).point(
            lambda v: 20 + v * 100 // 255
        ).convert("RGB")
        self.viewer._present(dark)
        self.assertGreaterEqual(self.viewer._picture.convert("L").getextrema()[1], 250)
        self.assertIs(self.viewer._web_raw, self.viewer._picture)
        self.viewer.brighten.set(False)
        self.viewer._present(dark)
        self.assertIs(self.viewer._picture, dark)

    def test_after_a_pause_or_a_switch_the_new_levels_count_at_once(self) -> None:
        from mipc_local.app import Brightener

        dim = Image.linear_gradient("L").resize((640, 360)).point(
            lambda v: 20 + v * 60 // 255
        ).convert("RGB")
        day = Image.linear_gradient("L").resize((640, 360)).convert("RGB")
        smooth = Brightener()
        for n in range(30):
            smooth.apply(dim, n / 15)
        # A snapshot ten seconds later: its own levels, not the stream's.
        self.assertIs(smooth.apply(day, 12.0), day)
        for n in range(30):
            smooth.apply(dim, 20 + n / 15)
        smooth.reset()
        self.assertIs(smooth.apply(day, 22.1), day)

    def test_a_night_switch_starts_brighten_afresh(self) -> None:
        dim = Image.linear_gradient("L").resize((1280, 720)).point(
            lambda v: 20 + v * 60 // 255
        ).convert("RGB")
        self.viewer._present(dim)
        self.assertIsNotNone(self.viewer._brightener.low)
        self.viewer._switch_quiet(1000.0)
        self.assertIsNone(self.viewer._brightener.low)

    def test_turning_it_off_shows_the_still_picture_at_once(self) -> None:
        dark = Image.linear_gradient("L").resize((1280, 720)).point(
            lambda v: 20 + v * 100 // 255
        ).convert("RGB")
        self.viewer._present(dark)
        self.assertIsNot(self.viewer._picture, dark)
        self.viewer.brighten.set(False)
        self.viewer._apply_brighten()
        self.assertIs(self.viewer._picture, dark)

    def test_the_choice_is_kept(self) -> None:
        from mipc_local.config import brighten, load_config

        self.assertTrue(self.viewer.brighten.get())
        self.viewer.brighten.set(False)
        self.viewer._apply_brighten()
        self.assertFalse(brighten(load_config(self.viewer.config_file)))
        self.assertIn("as the camera sends it", self.viewer.status.get())
        self.viewer.brighten.set(True)
        self.viewer._apply_brighten()
        self.assertTrue(brighten(load_config(self.viewer.config_file)))
        self.assertNotIn("brighten", load_config(self.viewer.config_file))


class MeterPictureTests(unittest.TestCase):
    def test_a_cell_score_is_its_mean_change_in_percent(self) -> None:
        from mipc_local.play import motion_peak

        width, height = 160, 96
        before = bytes(width * height * 3)
        after = bytearray(before)
        # A dark picture (no brightness gain) where a 3 by 3 cell block
        # changes by 254 of 255: 99 %, not rounded up.
        for y in range(16, 64):
            start = (y * width + 16) * 3
            after[start : start + 48 * 3] = bytes([254]) * (48 * 3)
        percent, box = motion_peak(before, bytes(after), width, height)
        self.assertEqual(percent, 99)
        self.assertEqual(box, (16, 16, 64, 64))

    def test_a_change_in_ignored_zones_reads_as_no_change(self) -> None:
        from mipc_local.play import ZONE_COLUMNS, ZONE_ROWS, motion_peak, zone_at

        rng = random.Random(9)
        width, height = 320, 192
        before = bytes(rng.randrange(40, 60) for _ in range(width * height * 3))
        after = bytearray(before)
        for y in range(48, 112):
            start = (y * width + 64) * 3
            after[start : start + 96 * 3] = bytes([250]) * (96 * 3)
        # Some noise everywhere, so the ranking has values to pick from.
        noisy = bytearray(after)
        for _ in range(4000):
            noisy[rng.randrange(len(noisy))] = rng.randrange(256)
        covered = frozenset(
            zone_at(x, y, width, height)
            for y in range(48, 112)
            for x in range(64, 160)
        )
        self.assertTrue(covered < {(c, r) for c in range(ZONE_COLUMNS) for r in range(ZONE_ROWS)})
        seen = motion_peak(before, bytes(noisy), width, height, covered)
        self.assertIsNone(seen[1])
        # Not ignored, the same block is motion.
        self.assertGreater(motion_peak(before, bytes(noisy), width, height)[0], seen[0])

    def test_a_passed_picture_gives_the_same_readings(self) -> None:
        rng = random.Random(4)
        width, height = 320, 192
        base = bytearray(rng.randrange(256) for _ in range(width * height * 3))
        frames = []
        for n in range(12):
            frame = bytearray(base)
            # A block that moves, and some noise.
            for y in range(40, 90):
                start = (y * width + 20 * n) * 3
                frame[start : start + 120] = bytes(255 for _ in range(120))
            for _ in range(300):
                frame[rng.randrange(len(frame))] = rng.randrange(256)
            frames.append(bytes(frame))
        for ignore in (frozenset(), frozenset({(3, 3), (4, 3), (5, 4)})):
            plain, given = MotionMeter(), MotionMeter()
            plain.ignore = given.ignore = ignore
            for n, frame in enumerate(frames):
                picture = Image.frombytes("RGB", (width, height), frame)
                self.assertEqual(
                    plain.read(frame, n / 15, width, height),
                    given.read(frame, n / 15, width, height, picture),
                )
                self.assertEqual(plain.box, given.box)


if __name__ == "__main__":
    unittest.main()
