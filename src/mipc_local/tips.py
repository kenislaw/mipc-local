"""Help that shows while the pointer rests on a control (#169).

Tk has no tooltip of its own. The tip is a small borderless window
under the control, or above it near the bottom of the screen. It also
shows on a disabled control, so a greyed button still says what it
does and what it needs first.
"""

import tkinter as tk

DELAY_MS = 500
WRAP_PX = 380


class HoverTip:
    def __init__(self, widget: tk.Misc, text: str) -> None:
        self.widget = widget
        self.text = text
        self._job: str | None = None
        self.window: tk.Toplevel | None = None
        widget.bind("<Enter>", self._later, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")
        widget.bind("<Destroy>", self.hide, add="+")

    def _later(self, _event: object = None) -> None:
        self._cancel()
        self._job = self.widget.after(DELAY_MS, self.show)

    def _cancel(self) -> None:
        if self._job is not None:
            try:
                self.widget.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def show(self) -> None:
        self._job = None
        if self.window is not None:
            return
        window = tk.Toplevel(self.widget)
        window.wm_overrideredirect(True)
        tk.Label(
            window,
            text=self.text,
            justify="left",
            wraplength=WRAP_PX,
            background="#ffffe0",
            foreground="#000000",
            relief="solid",
            borderwidth=1,
            padx=6,
            pady=4,
        ).pack()
        window.update_idletasks()
        width = window.winfo_reqwidth()
        height = window.winfo_reqheight()
        left = self.widget.winfo_rootx() + 8
        below = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        # Kept on the screen: left of the right edge, above the control
        # when there is no room under it.
        left = max(0, min(left, self.widget.winfo_screenwidth() - width - 4))
        if below + height > self.widget.winfo_screenheight() - 40:
            below = max(0, self.widget.winfo_rooty() - height - 4)
        window.wm_geometry(f"+{left}+{below}")
        self.window = window

    def hide(self, _event: object = None) -> None:
        self._cancel()
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None
