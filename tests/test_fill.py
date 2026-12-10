import unittest

from PIL import Image, ImageChops, ImageStat

from mipc_local.fill import Room, edge, grey
from mipc_local.vision import THUMB, lead_thumb

from test_positions import WORLD


def frame(x: int, y: int) -> Image.Image:
    """A 320 by 180 view of the room: 5 room pixels per thumbnail pixel."""
    return WORLD.crop((x, y, x + 480, y + 270)).resize((320, 180)).convert("RGB")


def look(picture: Image.Image) -> Image.Image:
    return lead_thumb(picture.tobytes(), *picture.size)


def differ(a: Image.Image, b: Image.Image) -> float:
    return sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / 3


class RoomTests(unittest.TestCase):
    def test_a_view_is_found_where_it_lies(self) -> None:
        # Foretold a few pixels off, as a press turns 0.8 to 1.3 times its
        # steps: found where its picture says (#288).
        room = Room()
        first = frame(300, 150)
        room.put(first, look(first), (0.0, 0.0))
        for dx, dy in ((6, 0), (-7, 3), (12, -5), (0, 0)):
            with self.subTest(dx=dx, dy=dy):
                view = frame(300 + 5 * dx, 150 + 5 * dy)
                self.assertEqual(room.find(look(view), (dx + 3, dy - 2)), (float(dx), float(dy)))

    def test_a_plain_view_is_not_found(self) -> None:
        # A dark view matches everywhere about as well: no place is taken.
        room = Room()
        plain = Image.new("RGB", (320, 180), (30, 30, 30))
        room.put(plain, look(plain), (0.0, 0.0))
        self.assertIsNone(room.find(look(plain), (2.0, 1.0)))

    def test_nothing_kept_there_is_not_found(self) -> None:
        room = Room()
        first = frame(300, 150)
        room.put(first, look(first), (0.0, 0.0))
        self.assertTrue(room.covers((10.0, 0.0)))
        self.assertFalse(room.covers((80.0, 0.0)))
        self.assertIsNone(room.find(look(frame(700, 150)), (80.0, 0.0)))

    def test_a_strip_shows_the_room_where_kept(self) -> None:
        # The room right of the shown picture, kept from earlier views: close
        # to the room itself, unlike the edge stretched (#288).
        room = Room()
        for x in range(300, 631, 30):
            view = frame(x, 150)
            room.put(view, look(view), ((x - 300) / 5, 0.0))
        shown = frame(330, 150).resize((640, 360))
        per = (THUMB[0] / 640, THUMB[1] / 360)
        strip = room.strip(shown, (6.0, 0.0), per, "right", 256, 0)
        # 480 room pixels across 640 shown ones.
        truth = WORLD.crop((330 + 480, 150, 330 + 480 + 192, 150 + 270)).resize(strip.size).convert("RGB")
        self.assertLess(differ(strip, truth), 8.0)
        self.assertGreater(differ(edge(shown, "right", 256, 0), truth), 4 * differ(strip, truth))

    def test_where_nothing_is_kept_the_edge_is_stretched(self) -> None:
        shown = frame(330, 150)
        per = (THUMB[0] / 320, THUMB[1] / 180)
        for side in ("left", "right", "top", "bottom"):
            with self.subTest(side=side):
                stretched = edge(shown, side, 40, 20)
                self.assertEqual(Room().strip(shown, (0.0, 0.0), per, side, 40, 20).tobytes(), stretched.tobytes())
                room = Room()
                room.put(shown, look(shown), (0.0, 0.0))
                self.assertEqual(room.strip(shown, None, per, side, 40, 20).tobytes(), stretched.tobytes())
        right = edge(shown, "right", 40, 20)
        self.assertEqual(right.size, (40, 220))
        # Each row the picture's last pixel; above and below, its corners.
        self.assertEqual(right.getpixel((39, 20 + 90)), shown.getpixel((319, 90)))
        self.assertEqual(right.getpixel((0, 0)), shown.getpixel((319, 0)))
        self.assertEqual(right.getpixel((0, 219)), shown.getpixel((319, 179)))
        self.assertEqual(edge(shown, "top", 40, 20).size, (320, 40))


    def test_a_night_picture_is_grey(self) -> None:
        day = frame(300, 150)
        tinted = Image.merge("RGB", (day.getchannel(0), day.getchannel(1).point(lambda v: v // 2), day.getchannel(2)))
        self.assertFalse(grey(tinted))
        self.assertTrue(grey(day.convert("L").convert("RGB")))

if __name__ == "__main__":
    unittest.main()
