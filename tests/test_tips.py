import tkinter as tk
import unittest
from tkinter import ttk

from mipc_local.tips import HoverTip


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


if __name__ == "__main__":
    unittest.main()
