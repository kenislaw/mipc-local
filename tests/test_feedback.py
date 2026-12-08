import io
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from mipc_local.app import Viewer
from mipc_local.web import app_page


class FeedbackTests(unittest.TestCase):
    """Each action says whether it worked (#143)."""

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

    def test_a_failed_settings_save_says_so(self) -> None:
        with mock.patch("mipc_local.app.save_config", side_effect=OSError("disk full")):
            self.assertFalse(self.viewer._save_setting(only_picture=True))
        self.assertEqual(self.viewer.status.get(), "Settings file not saved: disk full")

    def test_folder_saved_only_when_it_was(self) -> None:
        with mock.patch("mipc_local.app.save_config", side_effect=OSError("locked")):
            self.assertFalse(self.viewer._save_folder())
        self.assertIn("not saved", self.viewer.status.get())

    def test_copy_changes_say_what_they_do(self) -> None:
        self.viewer.copy_pc.set(True)
        self.viewer._apply_copy()
        self.assertIn("Copy to this PC on", self.viewer.status.get())
        self.assertIn("starts after Connect", self.viewer.status.get())
        self.viewer.session = object()
        self.viewer.watch.set(True)
        with mock.patch.object(self.viewer, "_start_watch") as start:
            self.viewer._apply_copy()
        start.assert_called_once()
        self.assertIn("restarting the picture", self.viewer.status.get())
        self.viewer.watch.set(False)
        self.viewer.copy_pc.set(False)
        with mock.patch.object(self.viewer, "_sync_copy"):
            self.viewer._apply_copy()
        self.assertTrue(self.viewer.status.get().startswith("Copy to this PC off"))

    def test_sliders_while_disconnected_are_kept_for_later(self) -> None:
        self.viewer._scale_pending = {"image"}
        self.viewer._apply_scales()
        self.assertEqual(
            self.viewer.status.get(), "Saved on this PC; sent to the camera on Connect"
        )

    def test_a_failed_slider_save_is_not_called_saved(self) -> None:
        self.viewer._scale_pending = {"image"}
        with mock.patch("mipc_local.app.save_config", side_effect=OSError("locked")):
            self.viewer._apply_scales()
        self.assertEqual(self.viewer.status.get(), "Settings file not saved: locked")
        with mock.patch("mipc_local.app.save_config", side_effect=OSError("locked")):
            self.viewer._apply_defaults()
        self.assertEqual(self.viewer.status.get(), "Settings file not saved: locked")

    def test_a_failed_save_while_connected_still_says_so(self) -> None:
        sent: list[int] = []

        class Session:
            def set_image(inner, setup) -> None:
                sent.append(setup.brightness)

        self.viewer.session = Session()
        self.viewer.brightness.set(33)
        self.viewer._scale_pending = {"image"}
        with mock.patch("mipc_local.app.save_config", side_effect=OSError("locked")):
            self.viewer._apply_scales()
        self.assertEqual(sent, [33])
        self.assertEqual(
            self.viewer.status.get(), "Picture saved; settings file not saved: locked"
        )
        # The next Connect sends the level chosen, not the old one.
        self.assertEqual(self.viewer._pending_sliders["brightness"], 33)
        with mock.patch("mipc_local.app.save_config", side_effect=OSError("locked")), \
                mock.patch.object(self.viewer, "_push_sliders", return_value=""):
            self.viewer._apply_defaults()
        self.assertEqual(
            self.viewer.status.get(), "Defaults saved; settings file not saved: locked"
        )

    def test_each_stream_attempt_starts_without_a_reason(self) -> None:
        self.viewer._stream_reason = "old reason"
        with mock.patch("mipc_local.play.find_ffmpeg", return_value=None):
            self.assertFalse(self.viewer._stream_loop(self.viewer._watch_gen, False))
        self.assertEqual(self.viewer._stream_reason, "")

    def test_copy_during_card_playback_waits(self) -> None:
        self.viewer.session = object()
        self.viewer.watch.set(True)
        self.viewer._card = object()
        with mock.patch.object(self.viewer, "_start_watch") as start:
            self.viewer._apply_copy()
        start.assert_not_called()
        self.assertIn("applies when card playback ends", self.viewer.status.get())

    def test_watch_with_copy_runs_the_piped_copy(self) -> None:
        commands: list[list[str]] = []

        def open_player(command, stdin=None):
            commands.append(command)
            raise OSError("not started")

        self.viewer.footage_dir.set(str(Path(self.folder.name) / "footage"))
        with mock.patch("mipc_local.play.open_player", open_player):
            self.assertFalse(
                self.viewer._decode_stream(self.viewer._watch_gen, "ffmpeg", "rtmp://192.168.1.9/live", True)
            )
            self.viewer._decode_stream(self.viewer._watch_gen, "ffmpeg", "rtmp://192.168.1.9/live", False)
        self.assertEqual(commands[0][-3:], ["-f", "nut", "pipe:1"])
        self.assertIn("-segment_time", commands[0])
        self.assertNotIn("-segment_time", commands[1])

    def test_connected_but_says_what_followed(self) -> None:
        class Session:
            def __init__(self, *_args: object) -> None:
                pass

            def connect(self) -> str:
                return ""

        self.viewer.session_factory = Session
        self.viewer.watch.set(False)
        with mock.patch.object(self.viewer, "_load_hardware", return_value="Camera did not answer"):
            self.viewer.connect()
        self.assertEqual(self.viewer.status.get(), "Connected, but: Camera did not answer")

    def test_browser_unmount_and_odd_digits(self) -> None:
        with mock.patch.object(self.viewer, "_disk_action") as disk:
            self.viewer._web_action("umount", {})
            self.viewer._web_action("mount", {})
        disk.assert_called_once_with("mount")
        self.viewer._web_action("umount", {})
        self.assertEqual(
            self.viewer.status.get(), "Unmount asks for a confirm: use the window on the PC"
        )
        self.assertIsNone(self.viewer._web_percent("\u00b2"))

    def test_browser_page_offers_only_what_works(self) -> None:
        page = app_page({"status": "", "watch": "0"}, "csrf").decode("utf-8")
        self.assertIn('value="mount"', page)
        for action in ("format", "repair", "umount"):
            self.assertNotIn(f'value="{action}"', page)

    def test_a_failed_snapshot_save_says_so(self) -> None:
        self.viewer._jpeg = b"jpeg"
        missing = str(Path(self.folder.name) / "no-such-folder" / "a.jpg")
        with mock.patch("mipc_local.app.filedialog.asksaveasfilename", return_value=missing):
            self.viewer.save()
        self.assertTrue(self.viewer.status.get().startswith("Not saved:"))

    def test_reconnecting_says_why(self) -> None:
        buffer = io.BytesIO()
        Image.new("RGB", (32, 18)).save(buffer, "JPEG")
        self.viewer._stream_reason = "no picture from the camera in 4 s"
        self.viewer._retry_frame(buffer.getvalue(), self.viewer._watch_gen)
        self.assertEqual(
            self.viewer.status.get(),
            "Reconnecting stream (no picture from the camera in 4 s)",
        )

    def test_browser_levels_and_card_actions_say_why(self) -> None:
        self.assertIsNone(self.viewer._web_percent("150"))
        self.assertIn("0 to 100", self.viewer.status.get())
        self.assertEqual(self.viewer._web_percent("40"), 40)
        with mock.patch.object(self.viewer, "_disk_action") as disk:
            self.viewer._web_action("format", {})
        disk.assert_not_called()
        self.assertIn("use the window on the PC", self.viewer.status.get())

    def test_browser_page_says_when_it_is_signed_out(self) -> None:
        page = app_page({"status": "", "watch": "0"}, "csrf").decode("utf-8")
        self.assertIn("Signed out: reload the page", page)
        self.assertIn("r.status===401", page)


if __name__ == "__main__":
    unittest.main()
