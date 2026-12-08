import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from mipc_local.review import RESCAN_S, Clip, FootageWindow


class FootageFeedbackTests(unittest.TestCase):
    """#157: what the Footage window says."""

    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.base = Path(self.folder.name)

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def test_a_missing_folder_says_so(self) -> None:
        window = FootageWindow(self.root, session=None, folder=self.base / "gone")
        self.assertEqual(window.status.get(), f"Folder not found: {self.base / 'gone'}")

    def test_focus_finds_new_footage_and_playing_keeps_its_line(self) -> None:
        window = FootageWindow(self.root, session=None, folder=self.base)
        self.assertTrue(window.status.get().startswith("No saved footage in "))
        (self.base / "20261206-100000.mp4").write_bytes(b"x" * 4096)
        event = mock.Mock(widget=window.window)
        # Too soon after the last read: nothing.
        window._focus_scan(event)
        self.assertFalse(window._clips)
        window._scanned_at = time.monotonic() - RESCAN_S - 1
        window._focus_scan(event)
        self.assertEqual(len(window._clips), 1)
        self.assertEqual(window.status.get(), "Grey has no recording.")
        window._alive = True
        window.status.set("Playing the copy on this PC.")
        window.refresh()
        self.assertEqual(window.status.get(), "Playing the copy on this PC.")
        window._alive = False

    def test_a_click_on_a_drawn_short_clip_plays_it(self) -> None:
        # Two clips a day apart: the short one is under a pixel wide by
        # time, drawn wider.
        (self.base / "20261206-100000.mp4").write_bytes(b"x" * 4096)
        (self.base / "20261207-100000.mp4").write_bytes(b"x" * 4096)
        window = FootageWindow(self.root, session=None, folder=self.base)
        first = window._clips[0]
        # The bar shows one day (#172): the day of that clip.
        from mipc_local.review import day_start

        window._show_day(day_start(first.start))
        x = int(window._x_of(first.start)) + 1
        with mock.patch.object(window, "_play") as play:
            window._on_bar(mock.Mock(x=x))
        play.assert_called_once()
        self.assertIs(play.call_args.args[0], first)
        # From its start: the click is past its end by time.
        self.assertEqual(play.call_args.args[1], 0.0)
        # One pixel past the drawn piece is a gap.
        from mipc_local.review import _span_piece

        piece = _span_piece(
            first.start, first.end, window._origin, window._span, window._bar_width(), "file", ""
        )
        with mock.patch.object(window, "_play") as play:
            window._on_bar(mock.Mock(x=piece.x + piece.width))
        play.assert_not_called()

    def test_a_gap_click_while_playing_keeps_playing(self) -> None:
        (self.base / "20261206-100000.mp4").write_bytes(b"x" * 4096)
        (self.base / "20261207-100000.mp4").write_bytes(b"x" * 4096)
        window = FootageWindow(self.root, session=None, folder=self.base)
        gap = int(window._bar_width() / 2)
        window._alive = True
        cursor = window._cursor
        window._on_bar(mock.Mock(x=gap))
        self.assertEqual(window.status.get(), "No recording in that gap. Still playing.")
        self.assertEqual(window._cursor, cursor)
        window._alive = False

    def test_start_in_a_gap_says_which_recording(self) -> None:
        (self.base / "20261206-100000.mp4").write_bytes(b"x" * 4096)
        (self.base / "20261207-100000.mp4").write_bytes(b"x" * 4096)
        window = FootageWindow(self.root, session=None, folder=self.base)
        second = window._clips[1]
        window._cursor = second.start - 3600

        def play(clip, offset):
            window._alive = True
            window.status.set("Playing the copy on this PC.")

        with mock.patch.object(window, "_play", play):
            window._start_at_cursor()
        self.assertIn("the next recording", window.status.get())
        window._alive = False

    def test_the_sound_label_says_when_nothing_plays(self) -> None:
        clip_path = self.base / "20261206-100000.mp4"
        clip_path.write_bytes(b"x" * 4096)
        window = FootageWindow(self.root, session=None, folder=self.base)
        window._ffmpeg_lookup = lambda: "ffmpeg"
        with mock.patch("mipc_local.review.file_command", side_effect=ValueError("x")):
            window._play(window._clips[0], 0)
        # No audio track in this file.
        self.assertEqual(window.sound.get(), "Sound 70% (none in this clip)")
        window.volume.set(40)
        window._on_sound("40")
        self.assertEqual(window.sound.get(), "Sound 40% (none in this clip)")
        # The sound thread's problem shows on the clock tick, never over
        # the clip's own note.
        window._audio = mock.Mock(problem="no sound device")
        window._sound_check()
        self.assertEqual(window.sound.get(), "Sound 40% (none in this clip)")
        window._sound_note = ""
        window._sound_check()
        self.assertEqual(window.sound.get(), "Sound 40% (no sound device)")
        # The clock tick is what shows it.
        window._sound_note = ""
        window.sound.set("Sound 40%")
        window._clock()
        self.assertEqual(window.sound.get(), "Sound 40% (no sound device)")
        window._audio = None
        # A new play starts without the last clip's note, even when it
        # stops early (ffmpeg missing).
        window._ffmpeg_lookup = lambda: None
        window._play(window._clips[0], 0)
        self.assertEqual(window.sound.get(), "Sound 40%")

    def test_the_sound_thread_reports_without_tk(self) -> None:
        from mipc_local.review import CardAudio

        audio = CardAudio("pipe", lambda: 70, mock.Mock())
        with mock.patch("mipc_local.review._create_pipe", return_value=None):
            audio._loop()
        self.assertEqual(audio.problem, "no sound: the sound pipe did not open")

        class Mute:
            ok = False

            def close(self) -> None:
                pass

        audio = CardAudio("pipe", lambda: 70, mock.Mock())
        kernel = mock.Mock()
        kernel.ReadFile.return_value = 0
        with mock.patch("mipc_local.review._create_pipe", return_value=1), \
                mock.patch("mipc_local.review._kernel", return_value=kernel), \
                mock.patch("mipc_local.review._Speaker", Mute):
            audio._playing.wait.return_value = True
            audio._loop()
        self.assertEqual(audio.problem, "no sound device")

    def test_ffmpeg_reasons_are_short_and_private(self) -> None:
        import io

        from mipc_local.review import _watch_errors, ffmpeg_reason, stopped

        found: dict = {}
        last: list[str] = []
        _watch_errors(
            io.BytesIO(
                b"Stream #0:0: Video: h264, yuv420p, 1280x720\n"
                b"[mov @ 0001] stream 0, offset 0x561dd: partial file\n"
                b"frame=    0 fps=0.0 q=0.0 Lsize=       0KiB\n"
            ),
            found,
            last,
        )
        self.assertEqual(found["size"], (1280, 720))
        self.assertIn("partial", found)
        self.assertEqual(ffmpeg_reason(last), "partial file")
        self.assertEqual(stopped(last), "Playback stopped: partial file")
        self.assertEqual(stopped([]), "Playback stopped")
        self.assertEqual(ffmpeg_reason(["rtmp://10.1.2.3/x: Connection refused"]), "")

    def test_the_first_picture_turns_opening_into_playing(self) -> None:
        from mipc_local.review import OPENING, PLAYING

        window = FootageWindow(self.root, session=None, folder=self.base)
        window.status.set(OPENING)
        window._latest = (window._play_gen, bytes(16 * 16 * 3), 16, 16)
        window._paint(window._play_gen)
        self.assertEqual(window.status.get(), PLAYING)

    def test_after_the_end_start_plays_the_clip_again(self) -> None:
        (self.base / "20261206-100000.mp4").write_bytes(b"x" * 4096)
        window = FootageWindow(self.root, session=None, folder=self.base)
        clip = window._clips[0]
        window._cursor = clip.end
        window._alive = True
        window._finished(window._play_gen)
        self.assertEqual(window._cursor, clip.start)
        self.assertEqual(window.status.get(), "Playback finished")

    def test_an_unreadable_copy_says_which(self) -> None:
        clip_path = self.base / "20261206-100000.mp4"
        clip_path.write_bytes(b"x" * 4096)
        window = FootageWindow(self.root, session=None, folder=self.base)
        window._ffmpeg_lookup = lambda: "ffmpeg"
        window.motion.set("Sampled motion 40%")
        clip = window._clips[0]
        with mock.patch("mipc_local.review.file_command", side_effect=OSError("io")):
            window._play(clip, 0)
        self.assertEqual(window.status.get(), f"Cannot read {clip_path.name}")
        self.assertEqual(window.motion.get(), "Sampled still")
        self.assertEqual(window.transport.get(), "Start")


if __name__ == "__main__":
    unittest.main()
