import tempfile
import tkinter as tk
import unittest
from collections.abc import Iterator
from pathlib import Path
from tkinter import ttk
from unittest import mock

from mipc_local.tips import HoverTip, tip_of

# What a person presses or ticks: each one says what it does (#213).
CONTROLS = (
    ttk.Button,
    ttk.Checkbutton,
    ttk.Radiobutton,
    tk.Button,
    tk.Checkbutton,
    tk.Radiobutton,
)
TIP_MIN = 40


def controls(widget: tk.Misc) -> Iterator[tk.Misc]:
    for child in widget.winfo_children():
        if isinstance(child, CONTROLS):
            yield child
        yield from controls(child)


class HoverTipTests(unittest.TestCase):
    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        self.root.geometry("200x100+0+0")

    def tearDown(self) -> None:
        self.root.destroy()

    def test_a_disabled_button_shows_its_tip_and_hides_it(self) -> None:
        button = ttk.Button(self.root, text="Format")
        button.pack()
        button.state(["disabled"])
        tip = HoverTip(button, "Erases everything on the SD card.")
        self.root.update()
        button.event_generate("<Enter>")
        self.assertIsNone(tip.window)
        self.assertIsNotNone(tip._job)
        tip.show()
        self.assertIsNotNone(tip.window)
        label = tip.window.winfo_children()[0]
        self.assertEqual(label.cget("text"), "Erases everything on the SD card.")
        button.event_generate("<Leave>")
        self.assertIsNone(tip.window)
        self.assertIsNone(tip._job)

    def test_the_tip_stays_by_the_app_window(self) -> None:
        self.root.geometry("500x120+100+100")
        self.root.update()
        button = ttk.Button(self.root, text="Unmount")
        button.pack(side="bottom", anchor="e")
        tip = HoverTip(button, "Stops using the SD card. " * 8)
        self.root.update()
        tip.show()
        tip.window.update()
        right = self.root.winfo_rootx() + self.root.winfo_width()
        self.assertLessEqual(tip.window.winfo_x() + tip.window.winfo_width(), right)
        self.assertGreaterEqual(tip.window.winfo_x(), self.root.winfo_rootx())
        # No room under the bottom button: the tip shows above it.
        self.assertLess(tip.window.winfo_y(), button.winfo_rooty())
        tip.hide()


class EveryControlTipTests(unittest.TestCase):
    """Every button and box the viewer shows has a tip (#213)."""

    def setUp(self) -> None:
        try:
            self.root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"no display: {exc}")
        self.root.withdraw()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.addCleanup(self.root.destroy)

    def untipped(self, where: str, found: list[tk.Misc], least: int) -> list[str]:
        # Not a scan of an empty window.
        self.assertGreaterEqual(len(found), least, where)
        return [
            f"{where}: {control.cget('text') or control.cget('textvariable')}"
            for control in found
            if tip_of(control) is None or len(tip_of(control).text) < TIP_MIN
        ]

    def test_every_window_control_has_a_tip(self) -> None:
        from mipc_local.app import BusyNotice, Viewer

        viewer = Viewer(self.root, config_file=Path(self.folder.name) / "config.json")
        viewer.footage_dir.set(self.folder.name)
        # Settings opens once a session exists; a session that can do
        # nothing leaves every part empty, with no camera.
        viewer.session = object()
        # Not shown: the window is built the same way off screen.
        with mock.patch("mipc_local.app.center_window"):
            viewer._open_settings()
        settings = viewer._settings.window
        settings.withdraw()
        viewer._open_footage()
        footage = viewer._footage.window
        missing = self.untipped("Settings", list(controls(settings)), 11)
        missing += self.untipped("Footage", list(controls(footage)), 10)
        main = [c for c in controls(self.root) if c.winfo_toplevel() is self.root]
        missing += self.untipped("Main", main, 49)
        # The small move window's Stop, built without showing it.
        with mock.patch.object(tk.Toplevel, "deiconify"):
            busy = BusyNotice(self.root, "Camera", "Going", on_stop=lambda: None)
        missing += self.untipped("Move", list(controls(busy.window)), 1)
        busy.close()
        self.assertEqual(missing, [])
        # The step slider says what it does too.
        self.assertGreaterEqual(len(tip_of(viewer._step_slider).text), TIP_MIN)


class MoveNoteTests(unittest.TestCase):
    def test_the_move_note_says_what_the_code_does(self) -> None:
        # The tip's numbers come from the code: a change there must show
        # here (#224).
        from mipc_local.app import (
            DIAGONALS,
            LEAD_MOST,
            MOVE_NOTE,
            PICTURE_LAG_S,
            SLACK_STEPS,
            SPEED_FROM_STEPS,
            SPEED_LEAST_SEEN,
            TIPS,
        )

        self.assertIn(f"adds {SLACK_STEPS[0]} steps of pan or {SLACK_STEPS[1]} of tilt", MOVE_NOTE)
        self.assertIn(f"about {PICTURE_LAG_S} s behind", MOVE_NOTE)
        self.assertIn(f"at most {LEAD_MOST} of the picture", MOVE_NOTE)
        self.assertIn(f"{SPEED_FROM_STEPS} pan steps or more", TIPS["Go"])
        self.assertEqual(SPEED_LEAST_SEEN, 3)
        self.assertIn("three flat moves", TIPS["Go"])
        for name in ("Up", "Down", "Left", "Right"):
            self.assertTrue(TIPS[name].endswith(MOVE_NOTE), name)
        for diagonal in DIAGONALS:
            self.assertTrue(diagonal[3].endswith(MOVE_NOTE), diagonal[2])
        self.assertIn("gears' play", TIPS["Go"])

if __name__ == "__main__":
    unittest.main()
