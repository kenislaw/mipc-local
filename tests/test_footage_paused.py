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
    """Sends its picture size and one frame, then exits with ``code``
    half a second later, while the window is paused."""

    def __init__(self, code: int) -> None:
        self.stderr = io.BytesIO(b"Stream #0:0: Video: rawvideo, rgb24, 16x16\n")
        self.stdout = io.BytesIO(bytes(16 * 16 * 3))
        self.code = code
        self.ends = time.monotonic() + 0.5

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

    def test_a_failure_while_paused_is_said_at_once(self) -> None:
        self.assertEqual(
            self.run_paused(1), ["Playback stopped: ffmpeg ended while paused"]
        )

    def test_a_clean_exit_while_paused_waits_for_resume(self) -> None:
        self.assertEqual(self.run_paused(0), [])


if __name__ == "__main__":
    unittest.main()
