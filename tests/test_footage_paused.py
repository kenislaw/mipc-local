import gc
import io
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from unittest import mock

from mipc_local.review import FootageWindow


class FakePlayer:
    """Sends its picture size, ``frames`` frames and ``errors`` lines,
    then exits with ``code`` ``after`` seconds later."""

    def __init__(
        self, code: int, frames: int = 1, errors: bytes = b"", after: float = 0.5,
        size: bool = True,
    ) -> None:
        head = b"Stream #0:0: Video: rawvideo, rgb24, 16x16\n" if size else b""
        self.stderr = io.BytesIO(head + errors)
        self.stdout = io.BytesIO(bytes(16 * 16 * 3) * frames)
        self.code = code
        self.ends = time.monotonic() + after

    def poll(self) -> int | None:
        return self.code if time.monotonic() >= self.ends else None

    def terminate(self) -> None:
        pass

    def kill(self) -> None:
        pass

    def wait(self, timeout: float | None = None) -> int:
        return self.code


class PausedExitTests(unittest.TestCase):
    """#157 item 12: ffmpeg ending while the clip is paused."""

    def setUp(self) -> None:
        # Tk objects left by earlier tests must be freed here, on the
        # main thread: freed by the garbage collector on a play loop's
        # thread, each one waits for a main loop that is not running,
        # and the loop's stderr reader falls seconds behind (#176).
        gc.collect()
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.window = FootageWindow(
            self.root, session=None, folder=Path(self.folder.name)
        )

    def tearDown(self) -> None:
        self.root.destroy()
        self.folder.cleanup()

    def run_paused(self, code: int) -> list[str]:
        """What the play loop reports within 2 s; it runs on its own
        thread, so the report is caught before it reaches Tk."""
        window = self.window
        window._play_gen += 1
        generation = window._play_gen
        window._run.clear()  # paused
        said: list[str] = []
        window._fail_later = lambda text, gen: said.append(text)
        window._finish_later = lambda gen: said.append("finished")
        # The loop's own Tk calls come from its thread: under a busy
        # machine they raised "main thread is not in main loop" and the
        # play read as stopped (#176). As run_playing does.
        window.window.after = lambda ms, fn=None, *args: None
        with mock.patch(
            "mipc_local.review.open_player", lambda command: FakePlayer(code)
        ):
            loop = threading.Thread(
                target=window._play_loop,
                args=(generation, None, "", "", ["ffmpeg"]),
                daemon=True,
            )
            loop.start()
            loop.join(2)
        window._play_gen += 1  # ends a loop that still waits
        loop.join(2)
        return said

    def test_a_size_read_late_still_plays(self) -> None:
        # ffmpeg exits before its stderr is read: the size line is still
        # in the pipe, and the play is not "stopped" (#190).
        from mipc_local import review

        real = review._watch_errors

        def late(*args) -> None:
            time.sleep(0.7)
            real(*args)

        with mock.patch.object(review, "_watch_errors", late):
            said = self.run_playing(FakePlayer(0, frames=2, after=0.1))
        self.assertEqual(said, ["finished"])

    def test_a_failure_while_paused_is_said_at_once(self) -> None:
        self.assertEqual(
            self.run_paused(1), ["Playback stopped: ffmpeg ended while paused"]
        )

    def test_a_clean_exit_while_paused_waits_for_resume(self) -> None:
        self.assertEqual(self.run_paused(0), [])

    def run_playing(self, player: FakePlayer) -> list[str]:
        """What the loop says at the end of a play that runs."""
        window = self.window
        window._play_gen += 1
        generation = window._play_gen
        window._run.set()
        said: list[str] = []
        window._fail_later = lambda text, gen: said.append(text)
        window._finish_later = lambda gen: said.append("finished")
        window.window.after = lambda ms, fn=None, *args: None
        with mock.patch("mipc_local.review.open_player", lambda command: player):
            loop = threading.Thread(
                target=window._play_loop,
                args=(generation, None, "", "", ["ffmpeg"]),
                daemon=True,
            )
            loop.start()
            loop.join(5)
        window._play_gen += 1
        return said

    def test_how_a_play_ends(self) -> None:
        partial = b"[mov @ 01] stream 0, offset 0x1: partial file\n"
        invalid = b"x.mp4: Invalid data found when processing input\n"
        cases = [
            # Pictures and a clean exit: the end.
            (FakePlayer(0, frames=3, after=0), ["finished"]),
            # Pictures, then an error exit.
            (FakePlayer(1, frames=3, errors=invalid, after=0),
             ["Playback stopped: Invalid data found when processing input"]),
            # Pictures, then "partial file": the copy ends early.
            (FakePlayer(0, frames=3, errors=partial, after=0),
             ["Playback stopped: the copy ends early (partial file)"]),
            # No picture, with an error: stopped, with the reason.
            (FakePlayer(0, frames=0, errors=invalid, after=0),
             ["Playback stopped: Invalid data found when processing input"]),
            # No picture and no error: a start at the very end.
            (FakePlayer(0, frames=0, after=0), ["finished"]),
            # No picture size at all: stopped, with the reason.
            (FakePlayer(1, frames=0, errors=invalid, after=0, size=False),
             ["Playback stopped: Invalid data found when processing input"]),
        ]
        for player, expected in cases:
            self.assertEqual(self.run_playing(player), expected)

    def test_resume_before_the_first_picture_keeps_opening(self) -> None:
        from mipc_local.review import OPENING, PLAYING

        window = self.window
        window._from_copy = True
        window._frame_at = 0.0
        window._resume()
        self.assertEqual(window.status.get(), OPENING)
        window._frame_at = 1.0
        window._resume()
        self.assertEqual(window.status.get(), PLAYING)


if __name__ == "__main__":
    unittest.main()
