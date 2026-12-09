import io
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mipc_local.app import (
    Viewer,
    next_zoom,
    pixel_doubling,
    watch_status,
    zoom_box,
)


class ZoomMathTests(unittest.TestCase):
    def test_zoom_box(self) -> None:
        self.assertEqual(zoom_box(1280, 720, 1.0, 0.5, 0.5), (0, 0, 1280, 720))
        self.assertEqual(zoom_box(1280, 720, 2.0, 0.5, 0.5), (320, 180, 960, 540))
        # Near an edge the box moves inside, it does not shrink.
        self.assertEqual(zoom_box(1280, 720, 2.0, 0.0, 0.0), (0, 0, 640, 360))
        self.assertEqual(zoom_box(1280, 720, 4.0, 1.0, 1.0), (960, 540, 1280, 720))

    def test_pixel_doubling_only_at_whole_factors(self) -> None:
        for upscale in (2.0, 3.0, 4.0, 1.999, 8.0):
            self.assertTrue(pixel_doubling(upscale), upscale)
        for upscale in (1.0, 1.5, 1.9, 2.1, 2.25, 4.5, 0.5):
            self.assertFalse(pixel_doubling(upscale), upscale)

    def test_next_zoom(self) -> None:
        self.assertEqual(next_zoom(1.0, True), 1.5)
        self.assertEqual(next_zoom(4.0, True), 4.0)
        self.assertEqual(next_zoom(2.0, False), 1.5)
        self.assertEqual(next_zoom(1.0, False), 1.0)


class ViewerZoomTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.viewer = Viewer(
            self.root, config_file=Path(self.folder.name) / "config.json"
        )
        self.viewer._present(Image.new("RGB", (1280, 720)))

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def wheel(self, x: int, y: int, delta: int) -> None:
        self.viewer._wheel(mock.Mock(x=x, y=y, delta=delta))

    def test_wheel_zooms_around_the_cursor_and_right_click_resets(self) -> None:
        left, top, shown_w, shown_h, crop = self.viewer._placed
        self.assertEqual(crop, (0, 0, 1280, 720))
        self.wheel(left, top, 120)
        self.assertEqual(self.viewer._zoom, 1.5)
        self.assertEqual(self.viewer._placed[4][:2], (0, 0))
        self.assertIn("Zoom 1.5x", self.viewer.status.get())
        # The point under the cursor, the corner of the 1.5x view at
        # (853, 480), becomes the center of the 2x view.
        left, top, shown_w, shown_h, _crop = self.viewer._placed
        self.wheel(left + shown_w, top + shown_h, 120)
        self.assertEqual(self.viewer._zoom, 2.0)
        self.assertEqual(self.viewer._placed[4], (533, 300, 1173, 660))
        self.wheel(left, top, -120)
        self.assertEqual(self.viewer._zoom, 1.5)
        self.viewer._zoom_reset()
        self.assertEqual(self.viewer._zoom, 1.0)
        self.assertEqual(self.viewer._placed[4], (0, 0, 1280, 720))

    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        self.viewer._zone_press(mock.Mock(x=start[0], y=start[1]))
        self.viewer._zone_drag(mock.Mock(x=end[0], y=end[1]))
        self.viewer._zone_release()

    def test_drag_moves_the_zoomed_picture(self) -> None:
        self.viewer._zoom = 2.0
        self.viewer._draw()
        left, top, shown_w, shown_h, crop = self.viewer._placed
        self.assertEqual(crop, (320, 180, 960, 540))
        # A drag of a quarter of the shown width moves the picture with
        # the pointer: the view goes left by a quarter of 640 px.
        self.drag((left + 200, top + 100), (left + 200 + shown_w // 4, top + 100))
        crop = self.viewer._placed[4]
        self.assertAlmostEqual(crop[0], 320 - 160, delta=2)
        self.assertEqual(crop[1], 180)
        self.assertIsNone(self.viewer._pan_from)
        self.assertEqual(str(self.viewer.stage.cget("cursor")), "")
        # Far past the edge stops at it, and a drag back moves at once.
        self.drag((left, top), (left + 5 * shown_w, top + 5 * shown_h))
        self.assertEqual(self.viewer._placed[4], (0, 0, 640, 360))
        self.drag((left + 100, top), (left, top))
        self.assertGreater(self.viewer._placed[4][0], 0)

    def test_a_vertical_drag_uses_the_height_scale(self) -> None:
        # A 16:9 picture: the vertical scale differs from the horizontal.
        self.viewer._zoom = 2.0
        self.viewer._draw()
        left, top, shown_w, shown_h, crop = self.viewer._placed
        self.drag((left + 100, top + 100), (left + 100, top + 120))
        moved = crop[1] - self.viewer._placed[4][1]
        self.assertAlmostEqual(moved, 20 * (crop[3] - crop[1]) / shown_h, delta=1.5)

    def test_a_drag_back_after_a_wheel_zoom_at_a_corner_moves_at_once(self) -> None:
        left, top, _w, _h, _crop = self.viewer._placed
        self.wheel(left, top, 120)
        self.wheel(left, top, 120)
        self.assertEqual(self.viewer._placed[4][:2], (0, 0))
        left, top = self.viewer._placed[:2]
        self.drag((left + 300, top + 200), (left + 200, top + 200))
        self.assertGreater(self.viewer._placed[4][0], 0)

    def test_the_wheel_or_a_lost_release_ends_a_drag(self) -> None:
        self.viewer._zoom = 2.0
        self.viewer._draw()
        left, top = self.viewer._placed[:2]
        self.viewer._zone_press(mock.Mock(x=left + 100, y=top + 100))
        self.wheel(left + 100, top + 100, 120)
        self.assertIsNone(self.viewer._pan_from)
        crop = self.viewer._placed[4]
        self.viewer._zone_drag(mock.Mock(x=left + 101, y=top + 100))
        self.assertEqual(self.viewer._placed[4], crop)
        self.viewer._zone_press(mock.Mock(x=left + 100, y=top + 100))
        self.viewer._end_pan()
        self.assertIsNone(self.viewer._pan_from)
        self.assertEqual(str(self.viewer.stage.cget("cursor")), "")

    def test_within_one_drag_a_drag_back_after_an_edge_moves_at_once(self) -> None:
        self.viewer._zoom = 2.0
        self.viewer._draw()
        left, top = self.viewer._placed[:2]
        self.viewer._zone_press(mock.Mock(x=left + 300, y=top + 200))
        # 800 px right: far past the left edge of the picture.
        self.viewer._zone_drag(mock.Mock(x=left + 1100, y=top + 200))
        self.assertEqual(self.viewer._placed[4][0], 0)
        # 20 px back, in the same drag: the view moves by 20 px now,
        # on that axis only.
        _l, _t, shown_w, _h, crop = self.viewer._placed
        self.viewer._zone_drag(mock.Mock(x=left + 1080, y=top + 200))
        moved = self.viewer._placed[4]
        self.assertAlmostEqual(moved[0], 20 * (crop[2] - crop[0]) / shown_w, delta=1)
        self.assertEqual(moved[1], crop[1])
        self.viewer._zone_release()

    def test_with_one_axis_at_its_edge_the_other_follows_the_pointer(self) -> None:
        self.viewer._zoom = 2.0
        self.viewer._draw()
        left, top, _w, shown_h, crop = self.viewer._placed
        scale = (crop[3] - crop[1]) / shown_h
        self.viewer._zone_press(mock.Mock(x=left + 300, y=top + 200))
        # x far past its edge, y 40 px down: y moves 40 px up the picture.
        self.viewer._zone_drag(mock.Mock(x=left + 1100, y=top + 240))
        self.assertEqual(self.viewer._placed[4][0], 0)
        self.assertAlmostEqual(self.viewer._placed[4][1], crop[1] - 40 * scale, delta=1)
        # y back 40 px, x still past its edge: y returns, x stays.
        self.viewer._zone_drag(mock.Mock(x=left + 1100, y=top + 200))
        self.assertEqual(self.viewer._placed[4][0], 0)
        self.assertAlmostEqual(self.viewer._placed[4][1], crop[1], delta=1)
        self.viewer._zone_release()

    def test_a_reset_or_lost_focus_ends_a_drag(self) -> None:
        self.viewer._zoom = 2.0
        self.viewer._draw()
        left, top = self.viewer._placed[:2]
        self.viewer._zone_press(mock.Mock(x=left + 100, y=top + 100))
        self.viewer._zoom_reset()
        self.assertIsNone(self.viewer._pan_from)
        self.viewer._zoom = 2.0
        self.viewer._draw()
        self.viewer._zone_press(mock.Mock(x=left + 100, y=top + 100))
        self.assertIn("_end_pan", self.viewer.stage.bind("<FocusOut>"))
        self.viewer._end_pan()
        self.assertEqual(str(self.viewer.stage.cget("cursor")), "")

    def test_a_press_at_the_whole_picture_does_nothing(self) -> None:
        left, top = self.viewer._placed[:2]
        result = self.viewer._zone_press(mock.Mock(x=left + 10, y=top + 10))
        self.assertIsNone(result)
        self.assertIsNone(self.viewer._pan_from)
        self.assertEqual(str(self.viewer.stage.cget("cursor")), "")

    def test_no_drag_at_the_whole_picture_or_while_editing_zones(self) -> None:
        left, top, shown_w, _h, _crop = self.viewer._placed
        self.drag((left + 100, top + 100), (left + 300, top + 100))
        self.assertEqual(self.viewer._placed[4], (0, 0, 1280, 720))
        self.assertIsNone(self.viewer._pan_from)
        self.viewer._zoom = 2.0
        self.viewer._draw()
        self.viewer.edit_zones.set(True)
        before = self.viewer._placed[4]
        left, top = self.viewer._placed[:2]
        self.drag((left + 100, top + 100), (left + 300, top + 100))
        self.assertEqual(self.viewer._placed[4], before)
        # The drag painted zones instead.
        self.assertTrue(self.viewer._motion.ignore)

    def test_motion_box_follows_the_zoom(self) -> None:
        self.viewer._zoom = 2.0
        self.viewer._frame_size = (1280, 720)
        # A box exactly on the zoomed part must cover the shown picture.
        self.viewer._motion_box = (320, 180, 960, 540)
        self.viewer._draw()
        left, top, shown_w, shown_h, crop = self.viewer._placed
        self.assertEqual(crop, (320, 180, 960, 540))
        boxes = [
            item
            for item in self.viewer.stage.find_withtag("pic")
            if self.viewer.stage.type(item) == "rectangle"
        ]
        self.assertEqual(len(boxes), 1)
        coords = [round(value) for value in self.viewer.stage.coords(boxes[0])]
        self.assertEqual(coords, [left, top, left + shown_w, top + shown_h])

    def test_magnification_is_exact_on_a_big_stage(self) -> None:
        # 1x fills the stage; 2x must then be twice that.
        with mock.patch.object(self.viewer, "_box", return_value=(1920, 1080)):
            self.viewer._draw()
            self.assertEqual(self.viewer._placed[2:4], (1920, 1080))
            self.viewer._zoom = 2.0
            self.viewer._draw()
            self.assertEqual(self.viewer._placed[2:4], (1920, 1080))
            crop = self.viewer._placed[4]
            self.assertEqual(crop[2] - crop[0], 640)

    def test_a_wide_stage_keeps_the_shape(self) -> None:
        with mock.patch.object(self.viewer, "_box", return_value=(1600, 600)):
            self.viewer._draw()
            self.assertEqual(self.viewer._placed[2:4], (1066, 600))
            self.viewer._zoom = 2.0
            self.viewer._draw()
            self.assertEqual(self.viewer._placed[2:4], (1066, 600))

    def test_box_is_clipped_to_the_picture(self) -> None:
        self.viewer._zoom = 4.0
        self.viewer._frame_size = (1280, 720)
        self.viewer._motion_box = (0, 0, 1280, 720)
        self.viewer._draw()
        left, top, shown_w, shown_h, _crop = self.viewer._placed
        boxes = [
            item
            for item in self.viewer.stage.find_withtag("pic")
            if self.viewer.stage.type(item) == "rectangle"
        ]
        coords = [round(value) for value in self.viewer.stage.coords(boxes[0])]
        self.assertEqual(coords, [left, top, left + shown_w, top + shown_h])

    def test_cursor_outside_goes_to_the_edge(self) -> None:
        left, top, shown_w, shown_h, _crop = self.viewer._placed
        self.wheel(left - 500, top - 500, 120)
        self.assertEqual(self.viewer._placed[4][:2], (0, 0))

    def test_bindings_and_watch_status(self) -> None:
        bound = self.viewer.stage.bind()
        self.assertIn("<MouseWheel>", bound)
        self.assertIn("<Button-3>", bound)
        self.assertIn("zoom 2x", watch_status(14.0, 14.0, None, False, zoom=2.0))
        self.assertNotIn("zoom", watch_status(14.0, 14.0, None, False))

    def test_no_box_outside_the_zoomed_part(self) -> None:
        self.viewer._zoom = 4.0
        self.viewer._focus = (1.0, 1.0)
        self.viewer._frame_size = (1280, 720)
        for box in ((0, 0, 100, 100), (1000, 0, 1100, 100)):
            self.viewer._motion_box = box
            self.viewer._draw()
            kinds = [
                self.viewer.stage.type(item)
                for item in self.viewer.stage.find_withtag("pic")
            ]
            self.assertNotIn("rectangle", kinds, box)

    def test_both_watch_paths_show_the_zoom(self) -> None:
        self.viewer._zoom = 2.0
        self.viewer._latest = (bytes(64 * 36 * 3), 64, 36, 14.0, 14.0)
        self.viewer._paint_latest(self.viewer._watch_gen)
        self.assertIn("zoom 2x", self.viewer.status.get())
        self.viewer.status.set("")
        buffer = io.BytesIO()
        Image.new("RGB", (64, 36)).save(buffer, "JPEG")
        self.viewer._last_motion = "13:05:10"
        self.viewer._watch_frame(buffer.getvalue(), self.viewer._watch_gen)
        self.assertIn("zoom 2x", self.viewer.status.get())
        self.assertIn("last motion 13:05:10", self.viewer.status.get())

    def test_a_new_session_starts_at_1x(self) -> None:
        class Fake:
            def __init__(self, *_args: object) -> None:
                pass

            def connect(self) -> str:
                return ""

        self.viewer.session_factory = Fake
        self.viewer.watch.set(False)
        self.viewer._zoom = 3.0
        self.viewer._focus = (0.9, 0.9)
        self.viewer.connect()
        self.assertEqual((self.viewer._zoom, self.viewer._focus), (1.0, (0.5, 0.5)))

    def test_filter_follows_the_scale(self) -> None:
        from PIL import Image as PilImage

        picture = self.viewer._picture
        seen: list[int] = []
        real = PilImage.Image.resize

        def spy(image, size, resample=None, *args, **kwargs):
            seen.append(resample)
            return real(image, size, resample, *args, **kwargs)

        with mock.patch.object(PilImage.Image, "resize", spy):
            for box, zoom in (
                ((2560, 1440), 1.0),
                ((1920, 1080), 1.5),
                ((1280, 720), 1.0),
                ((640, 360), 1.0),
            ):
                with mock.patch.object(self.viewer, "_box", return_value=box):
                    self.viewer._zoom = zoom
                    self.viewer._draw()
        # 2x whole: nearest; 2.25x: bicubic, sharper edges (#201); camera
        # size: no resize; smaller: bilinear.
        self.assertEqual(seen, [PilImage.NEAREST, PilImage.BICUBIC, PilImage.BILINEAR])
        self.assertIs(self.viewer._picture, picture)

    def test_saved_picture_is_whole(self) -> None:
        self.wheel(*self.viewer._placed[:2], 120)
        self.assertEqual(self.viewer._picture.size, (1280, 720))


if __name__ == "__main__":
    unittest.main()
