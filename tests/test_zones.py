import json
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mipc_local.app import ZONE_HINT, Viewer, watch_status
from mipc_local.config import load_config, motion_zones, save_config, zone_rows
from mipc_local.play import (
    ZONE_COLUMNS,
    ZONE_ROWS,
    MotionMeter,
    motion_peak,
    zone_at,
)

WIDTH, HEIGHT = 1280, 720


def frame_with_square(x0: int, y0: int, size: int = 80) -> bytes:
    raw = bytearray(WIDTH * HEIGHT * 3)
    for y in range(y0, y0 + size):
        start = (y * WIDTH + x0) * 3
        raw[start:start + size * 3] = b"\xff" * (size * 3)
    return bytes(raw)


class ZoneMathTests(unittest.TestCase):
    def test_zone_at_covers_the_picture(self) -> None:
        self.assertEqual(zone_at(0, 0, WIDTH, HEIGHT), (0, 0))
        self.assertEqual(
            zone_at(WIDTH - 1, HEIGHT - 1, WIDTH, HEIGHT),
            (ZONE_COLUMNS - 1, ZONE_ROWS - 1),
        )
        self.assertEqual(zone_at(640, 360, WIDTH, HEIGHT), (16, 9))
        # Outside the picture clamps to the edge zone.
        self.assertEqual(zone_at(-5, 9999, WIDTH, HEIGHT), (0, ZONE_ROWS - 1))

    def test_ignored_zone_does_not_count(self) -> None:
        quiet = bytes(WIDTH * HEIGHT * 3)
        moved = frame_with_square(80, 80)
        percent, box = motion_peak(quiet, moved, WIDTH, HEIGHT)
        self.assertGreater(percent, 8)
        self.assertEqual(box, (80, 80, 160, 160))
        # The square covers zones (2..3, 2..3): 40 px zones at 1280x720.
        covered = frozenset(
            (column, row) for column in range(2, 4) for row in range(2, 4)
        )
        percent, box = motion_peak(quiet, moved, WIDTH, HEIGHT, covered)
        self.assertEqual((percent, box), (0, None))
        # Zone row 2 ignored (y 80-119): a 16 px cell counts by its
        # center, so the cell at y 112-127 (center 120) still counts.
        half = frozenset((column, row) for column in range(2, 4) for row in (2,))
        _percent, box = motion_peak(quiet, moved, WIDTH, HEIGHT, half)
        self.assertEqual(box, (80, 112, 160, 160))

    def test_meter_keeps_zones_across_reset(self) -> None:
        meter = MotionMeter()
        meter.ignore = frozenset({(1, 1)})
        meter.reset()
        self.assertEqual(meter.ignore, frozenset({(1, 1)}))


class ZoneConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = tempfile.TemporaryDirectory()
        self.file = Path(self.folder.name) / "config.json"

    def tearDown(self) -> None:
        self.folder.cleanup()

    def test_round_trip_and_keep(self) -> None:
        zones = frozenset({(0, 0), (31, 17), (5, 9)})
        save_config(self.file, "192.168.1.9", "admin", zones=zones)
        self.assertEqual(motion_zones(load_config(self.file)), zones)
        stored = json.loads(self.file.read_text(encoding="utf-8"))
        self.assertEqual(stored["motion_ignore"][0][0], "#")
        # A save about something else keeps the zones.
        save_config(self.file, "192.168.1.9", "admin", alert=True)
        self.assertEqual(motion_zones(load_config(self.file)), zones)
        # Clearing them removes the key.
        save_config(self.file, "192.168.1.9", "admin", zones=frozenset())
        self.assertNotIn(
            "motion_ignore", json.loads(self.file.read_text(encoding="utf-8"))
        )

    def test_outside_the_grid_is_dropped(self) -> None:
        save_config(
            self.file, "h", "u", zones=frozenset({(32, 0), (-1, 2), (3, 3)})
        )
        self.assertEqual(motion_zones(load_config(self.file)), {(3, 3)})

    def test_bad_rows_mean_no_zones(self) -> None:
        good = zone_rows(frozenset({(1, 1)}))
        for rows in (
            good[:-1],
            good[:-1] + ["x" * ZONE_COLUMNS],
            good[:-1] + ["#" * (ZONE_COLUMNS - 1)],
            good[:-1] + [None],
            "#" * ZONE_ROWS,
        ):
            self.assertEqual(motion_zones({"motion_ignore": rows}), frozenset())


class ViewerZoneTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.file = Path(self.folder.name) / "config.json"
        save_config(self.file, "", "", zones=frozenset({(30, 16)}))
        self.viewer = Viewer(self.root, config_file=self.file)
        self.viewer._present(Image.new("RGB", (WIDTH, HEIGHT)))

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def point(self, column: float, row: float) -> mock.Mock:
        left, top, shown_w, shown_h, _crop = self.viewer._placed
        return mock.Mock(
            x=int(left + (column + 0.5) * shown_w / ZONE_COLUMNS),
            y=int(top + (row + 0.5) * shown_h / ZONE_ROWS),
            widget=self.viewer.stage,
        )

    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        self.viewer._zone_press(self.point(*start))
        self.viewer._zone_drag(self.point(*end))
        self.viewer._zone_release(self.point(*end))

    def shaded(self) -> list[int]:
        return [
            item
            for item in self.viewer.stage.find_withtag("zones")
            if self.viewer.stage.type(item) == "rectangle"
        ]

    def test_zones_load_from_the_config(self) -> None:
        self.assertEqual(self.viewer._motion.ignore, frozenset({(30, 16)}))

    def test_clicks_do_nothing_until_edit_is_on(self) -> None:
        self.drag((0, 0), (5, 0))
        self.assertEqual(self.viewer._motion.ignore, frozenset({(30, 16)}))
        self.assertEqual(self.viewer.stage.find_withtag("zones"), ())

    def test_drag_marks_a_line_and_saves(self) -> None:
        self.viewer.edit_zones.set(True)
        self.viewer._apply_zone_edit()
        self.drag((0, 0), (5, 0))
        marked = {(column, 0) for column in range(6)} | {(30, 16)}
        self.assertEqual(self.viewer._motion.ignore, marked)
        self.assertEqual(motion_zones(load_config(self.file)), marked)
        # One run in row 0 and one in row 16.
        self.assertEqual(len(self.shaded()), 2)
        # A drag that starts on a mark clears.
        self.drag((2, 0), (3, 0))
        self.assertEqual(
            self.viewer._motion.ignore, marked - {(2, 0), (3, 0)}
        )

    def test_delete_clears_and_typing_is_left_alone(self) -> None:
        self.viewer.edit_zones.set(True)
        entry = tk.Entry(self.root)
        self.assertIsNone(self.viewer._zones_clear(mock.Mock(widget=entry)))
        self.assertTrue(self.viewer._motion.ignore)
        self.viewer._zones_clear(mock.Mock(widget=self.viewer.stage))
        self.assertEqual(self.viewer._motion.ignore, frozenset())
        self.assertEqual(motion_zones(load_config(self.file)), frozenset())

    def test_zoomed_view_marks_the_zone_under_the_cursor(self) -> None:
        self.viewer.edit_zones.set(True)
        self.viewer._zoom = 2.0
        self.viewer._focus = (1.0, 1.0)
        self.viewer._draw()
        left, top, shown_w, shown_h, crop = self.viewer._placed
        self.assertEqual(crop, (640, 360, 1280, 720))
        # The middle of the zoomed view is picture pixel 960, 540.
        press = mock.Mock(x=left + shown_w // 2, y=top + shown_h // 2)
        self.viewer._zone_press(press)
        self.viewer._zone_release(press)
        self.assertIn((24, 13), self.viewer._motion.ignore)

    def test_a_drag_back_into_the_picture_starts_a_new_line(self) -> None:
        self.viewer.edit_zones.set(True)
        left, top, _w, _h, _crop = self.viewer._placed
        self.viewer._zone_press(self.point(0, 0))
        self.viewer._zone_drag(mock.Mock(x=left - 5, y=top - 5))
        self.viewer._zone_drag(self.point(10, 10))
        self.viewer._zone_release(None)
        self.assertEqual(
            self.viewer._motion.ignore, frozenset({(0, 0), (10, 10), (30, 16)})
        )

    def test_quick_second_press_is_a_zone_press(self) -> None:
        self.viewer.edit_zones.set(True)
        self.viewer._zone_press(self.point(4, 4))
        self.viewer._zone_release(None)
        self.assertIn((4, 4), self.viewer._motion.ignore)
        # Tk sends the second press of a double-click to the double binding.
        self.viewer._toggle_view(self.point(4, 4))
        self.viewer._zone_release(None)
        self.assertNotIn((4, 4), self.viewer._motion.ignore)
        self.assertFalse(self.viewer.picture_only.get())

    def test_press_beside_the_picture_marks_nothing(self) -> None:
        self.viewer.edit_zones.set(True)
        left, top, _w, _h, _crop = self.viewer._placed
        self.viewer._zone_press(mock.Mock(x=left - 3, y=top - 3))
        self.viewer._zone_drag(self.point(1, 1))
        self.viewer._zone_release(None)
        self.assertEqual(self.viewer._motion.ignore, frozenset({(30, 16)}))

    def test_double_click_keeps_the_view_while_editing(self) -> None:
        self.viewer.edit_zones.set(True)
        self.viewer._toggle_view()
        self.assertFalse(self.viewer.picture_only.get())

    def test_shading_only_while_editing_and_status_hint(self) -> None:
        self.assertEqual(self.shaded(), [])
        self.viewer.edit_zones.set(True)
        self.viewer._apply_zone_edit()
        self.assertEqual(len(self.shaded()), 1)
        self.assertEqual(self.viewer.status.get(), ZONE_HINT)
        self.assertIn(ZONE_HINT, watch_status(14.0, 14.0, None, False, editing=True))
        self.assertNotIn(ZONE_HINT, watch_status(14.0, 14.0, None, False))
        self.assertIn(
            "3 zones ignored", watch_status(14.0, 14.0, None, False, zones=3)
        )
        self.viewer.edit_zones.set(False)
        self.viewer._apply_zone_edit()
        self.assertEqual(self.viewer.stage.find_withtag("zones"), ())
        self.assertEqual(self.viewer.status.get(), "")


if __name__ == "__main__":
    unittest.main()
