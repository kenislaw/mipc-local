import unittest

from mipc_local.vision import THUMB, measure_shift, thumb

from test_positions import WORLD


def view(x: int, y: int):
    picture = WORLD.crop((x, y, x + 480, y + 270)).resize((320, 180))
    return thumb(picture.convert("RGB").tobytes(), 320, 180)


class LeadThumbTests(unittest.TestCase):
    def test_a_slow_brightness_change_is_less_than_a_one_pixel_turn(self) -> None:
        # The camera's exposure changes as a bright area turns into view.
        # In the plain thumbnail that change is larger than a turn of one
        # thumbnail pixel; the lead's thumbnail drops it (#237).
        from PIL import Image, ImageChops

        from mipc_local.vision import _cost, lead_thumb

        def frame(x: int):
            return WORLD.crop((x, 120, x + 480, 390)).resize((320, 180)).convert("RGB")

        picture = frame(300)
        ramp = Image.linear_gradient("L").rotate(90).resize(picture.size)
        lit = ImageChops.add(picture, Image.merge("RGB", [ramp.point(lambda v: v * 100 // 255)] * 3))
        for make, lighter in ((thumb, False), (lead_thumb, True)):
            base = make(picture.tobytes(), 320, 180)
            brightened = _cost(base, make(lit.tobytes(), 320, 180), 0, 0)
            turned = _cost(base, make(frame(305).tobytes(), 320, 180), 0, 0)
            with self.subTest(make=make.__name__):
                if lighter:
                    self.assertLess(brightened, turned / 2)
                else:
                    self.assertGreater(brightened, turned)


class ShiftTests(unittest.TestCase):
    def test_a_shift_is_measured_both_ways(self) -> None:
        base = view(300, 120)
        # A view 50 px right shows the picture 10 thumbnail px left.
        for (x, y), expect in (
            ((300, 120), (0, 0)),
            ((350, 120), (-10, 0)),
            ((300, 100), (0, 4)),
            ((240, 150), (12, -6)),
        ):
            dx, dy, cost, still = measure_shift(base, view(x, y))
            self.assertLessEqual(abs(dx - expect[0]), 1, (x, y))
            self.assertLessEqual(abs(dy - expect[1]), 1, (x, y))
            if expect != (0, 0):
                self.assertLess(cost, 0.7 * still)

    def test_a_shift_is_measured_to_a_fraction_of_a_pixel(self) -> None:
        from mipc_local.vision import subpixel

        base = view(300, 120)
        # One world px is 0.2 thumbnail px: under a pixel, the whole-pixel
        # search says 0 or 1, the fraction says how far (#199).
        for k in range(0, 11):
            moved = view(300 + k, 120)
            dx, dy, _cost, _still = measure_shift(base, moved)
            fx, fy = subpixel(base, moved, dx, dy)
            self.assertAlmostEqual(fx, -0.2 * k, delta=0.1)
            self.assertAlmostEqual(fy, 0.0, delta=0.1)
        for k in (2, 3, 7):
            moved = view(300, 120 + k)
            dx, dy, _cost, _still = measure_shift(base, moved)
            self.assertAlmostEqual(subpixel(base, moved, dx, dy)[1], -0.2 * k, delta=0.1)

    def test_a_flat_view_has_no_fraction(self) -> None:
        from PIL import Image

        from mipc_local.vision import subpixel

        flat = Image.new("L", THUMB, 120)
        self.assertEqual(subpixel(flat, flat, 0, 0), (0.0, 0.0))
        # At the edge of the picture there is nothing to compare.
        self.assertIsNone(subpixel(flat, flat, THUMB[0], 0))

    def test_the_search_reaches_as_far_up_as_down(self) -> None:
        from test_positions import Camera

        from mipc_local.vision import measure_shift, thumb

        # 115 world steps are 23 thumbnail pixels: up and down must
        # read the same size. Up stopped at 22 before (#175).
        camera = Camera(at=(300, 115), far=(700, 230))
        middle = thumb(*camera.frame())
        found = []
        for y in (230, 0):
            camera.at = (300, y)
            dx, dy, _cost, _still = measure_shift(middle, thumb(*camera.frame()))
            found.append(dy)
        # Exactly: a search that stops short reads 22 both ways.
        self.assertEqual(found, [23, -23])

    def test_unrelated_pictures_are_not_trusted(self) -> None:
        dx, dy, cost, still = measure_shift(view(0, 0), view(800, 280))
        self.assertGreater(cost, 0.7 * still)

    def test_wrong_sizes_give_none(self) -> None:
        small = view(0, 0).resize((10, 10))
        self.assertIsNone(measure_shift(small, view(0, 0)))
        self.assertEqual(view(0, 0).size, THUMB)


if __name__ == "__main__":
    unittest.main()
