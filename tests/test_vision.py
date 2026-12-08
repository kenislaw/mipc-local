import unittest

from mipc_local.vision import THUMB, measure_shift, thumb

from test_positions import WORLD


def view(x: int, y: int):
    picture = WORLD.crop((x, y, x + 480, y + 270)).resize((320, 180))
    return thumb(picture.convert("RGB").tobytes(), 320, 180)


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

    def test_the_search_reaches_as_far_up_as_down(self) -> None:
        from test_positions import Camera

        from mipc_local.vision import MAX_DY, measure_shift, thumb

        # 115 world steps are 23 thumbnail pixels: up and down must
        # read the same size. Up stopped at 22 before (#175).
        camera = Camera(at=(300, 115), far=(700, 230))
        middle = thumb(*camera.frame())
        found = []
        for y in (230, 0):
            camera.at = (300, y)
            dx, dy, _cost, _still = measure_shift(middle, thumb(*camera.frame()))
            found.append(dy)
        self.assertEqual(found[0], -found[1])
        self.assertLessEqual(abs(found[0]), MAX_DY + 1)

    def test_unrelated_pictures_are_not_trusted(self) -> None:
        dx, dy, cost, still = measure_shift(view(0, 0), view(800, 280))
        self.assertGreater(cost, 0.7 * still)

    def test_wrong_sizes_give_none(self) -> None:
        small = view(0, 0).resize((10, 10))
        self.assertIsNone(measure_shift(small, view(0, 0)))
        self.assertEqual(view(0, 0).size, THUMB)


if __name__ == "__main__":
    unittest.main()
