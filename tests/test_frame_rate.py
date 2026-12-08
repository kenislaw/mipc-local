import tempfile
import tkinter as tk
import unittest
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

    def test_choice_loads_and_waits_for_connect(self) -> None:
        save_config(self.file, "", "", frame_rate=False)
        root = tk.Tk()
        root.withdraw()
        try:
            viewer = Viewer(root, config_file=self.file)
            self.assertFalse(viewer.frame_rate.get())
            self.assertIs(viewer._image_setup().frame_rate, False)
            viewer.frame_rate.set(True)
            viewer._apply_frame_rate()
            self.assertIn("on Connect", viewer.status.get())
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
