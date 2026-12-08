import tempfile
import tkinter as tk
import unittest
import unittest.mock
from pathlib import Path

from mipc_local.app import Viewer
from mipc_local.config import frame_rate_first, load_config, save_config
from mipc_local.hardware import ImageSetup, image_set, parse_image


def setup(frame_rate: bool | None) -> ImageSetup:
    return ImageSetup("auto", 50, 50, 50, 50, frame_rate)


class ExposureFieldTests(unittest.TestCase):
    """Exposure priority, #145."""

    def test_left_out_until_chosen(self) -> None:
        sent = image_set("nid", "serial", setup(None))
        self.assertFalse([key for key in sent if "exposure" in key])
        sent = image_set("nid", "serial", setup(True))
        self.assertEqual(sent["dconf_exposure_priority"], "FrameRate")
        self.assertEqual(sent["dconf_exposure"], 1)
        self.assertEqual(sent["dconf_exposure_mode"], "AUTO")
        self.assertEqual(
            image_set("nid", "serial", setup(False))["dconf_exposure_priority"],
            "LowNoise",
        )

    def test_read_back(self) -> None:
        base = {"mode": "auto", "brightness": 50}
        self.assertIsNone(parse_image({"conf": base}).frame_rate)
        conf = {**base, "exposure": {"priority": "FrameRate"}}
        self.assertTrue(parse_image({"conf": conf}).frame_rate)
        conf = {**base, "exposure": {"priority": "LowNoise"}}
        self.assertFalse(parse_image({"conf": conf}).frame_rate)


class FrameRateViewerTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.file = Path(self.folder.name) / "config.json"
        self.viewer = Viewer(self.root, config_file=self.file)

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def session(self, reports: bool | None):
        sent: list[ImageSetup] = []

        class Session:
            def set_image(inner, image: ImageSetup) -> None:
                sent.append(image)

            def read_image(inner) -> ImageSetup:
                return setup(reports)

        self.viewer.session = Session()
        return sent

    def test_not_sent_until_chosen(self) -> None:
        sent = self.session(None)
        self.viewer._apply_image("Picture saved")
        self.assertIsNone(sent[0].frame_rate)

    def test_choice_is_sent_kept_and_checked(self) -> None:
        sent = self.session(None)
        self.viewer.frame_rate.set(True)
        self.viewer._apply_frame_rate()
        self.assertTrue(sent[-1].frame_rate)
        self.assertIn("does not report it", self.viewer.status.get())
        self.assertTrue(frame_rate_first(load_config(self.file)))
        # Later picture changes carry it.
        self.viewer._apply_image("Picture saved")
        self.assertTrue(sent[-1].frame_rate)
        self.session(True)
        self.viewer._apply_frame_rate()
        self.assertEqual(self.viewer.status.get(), "Frame rate first on: the camera kept it")
        self.session(False)
        self.viewer._apply_frame_rate()
        self.assertEqual(
            self.viewer.status.get(), "Frame rate first on: the camera did not keep it"
        )
        # The box shows the choice, whatever the camera reports.
        self.assertTrue(self.viewer.frame_rate.get())
        self.session(False)
        self.viewer.frame_rate.set(False)
        self.viewer._apply_frame_rate()
        self.assertEqual(self.viewer.status.get(), "Frame rate first off: the camera kept it")

    def test_choice_loads_and_needs_a_camera(self) -> None:
        save_config(self.file, "", "", frame_rate=False)
        root = tk.Tk()
        root.withdraw()
        try:
            viewer = Viewer(root, config_file=self.file)
            self.assertFalse(viewer.frame_rate.get())
            self.assertIs(viewer._image_setup().frame_rate, False)
            viewer.frame_rate.set(True)
            viewer._apply_frame_rate()
            self.assertIn("Connect first", viewer.status.get())
            self.assertFalse(viewer.frame_rate.get())
            self.assertIs(frame_rate_first(load_config(self.file)), False)
        finally:
            root.destroy()

    def test_a_refused_choice_is_undone_and_not_kept(self) -> None:
        class Refusing:
            def set_image(inner, image) -> None:
                raise OSError("refused")

            def read_image(inner) -> ImageSetup:
                return setup(None)

        self.viewer.session = Refusing()
        self.viewer.frame_rate.set(True)
        self.viewer._apply_frame_rate()
        self.assertEqual(self.viewer.status.get(), "refused")
        self.assertFalse(self.viewer.frame_rate.get())
        self.assertIsNone(self.viewer._image_setup().frame_rate)
        self.assertIsNone(frame_rate_first(load_config(self.file)))

    def test_connect_sends_a_choice_the_camera_does_not_report(self) -> None:
        from types import SimpleNamespace

        self.viewer._frame_rate_chosen = True
        pushed: list[int] = []
        state = SimpleNamespace(image=setup(None))
        with unittest.mock.patch.object(self.viewer, "_sliders_match", return_value=True), \
                unittest.mock.patch.object(
                    self.viewer, "_push_sliders", side_effect=lambda: pushed.append(1) or ""
                ):
            self.viewer._restore_sliders(state)
            self.assertEqual(pushed, [1])
            self.viewer._restore_sliders(SimpleNamespace(image=setup(True)))
            self.assertEqual(pushed, [1])


if __name__ == "__main__":
    unittest.main()
