"""Camera settings window: device facts, clock, picture text, name, restart.

Each part reads on its own. A part the camera refuses shows the reason
and stays empty; the other parts still work.
"""

import json
import tkinter as tk
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Protocol

from mipc_local.device import (
    NAME_MAX,
    OVERLAY_TEXT_MAX,
    Overlay,
    clock_offset,
    offset_text,
)
from mipc_local.hardware import HardwareError
from mipc_local.tips import HoverTip

RESTART_NOTE = (
    "Restart sent. The picture stops for about a minute. "
    "Press Connect when the camera is back."
)
# Shown while the pointer rests on each control (#213).
_SAVE_FIRST = (
    " Sent to the camera only by Save on the Label line. Greyed when the "
    "camera's picture text could not be read."
)
TIPS = {
    "Set camera clock from this PC": (
        "Sends this PC's time to the camera now. The camera has no internet "
        "route, so it cannot set its own clock. Card times and the time on "
        "the picture follow it. The camera keeps its own time zone. Needs "
        "Connect."
    ),
    "Date": "The camera draws the date on its picture." + _SAVE_FIRST,
    "Time": "The camera draws the time on its picture." + _SAVE_FIRST,
    "12-hour": (
        "The time on the picture in 12-hour form, not 24-hour." + _SAVE_FIRST
    ),
    "Weekday": "The camera draws the day of the week on its picture." + _SAVE_FIRST,
    "Label": (
        f"The camera draws the text in the box beside it on its picture, up "
        f"to {OVERLAY_TEXT_MAX} characters." + _SAVE_FIRST
    ),
    "Save picture text": (
        "Sends Date, Time, 12-hour, Weekday and Label, with the label text, "
        "to the camera. The date format stays as the camera has it. Needs "
        "the picture text read from the camera first: Read again."
    ),
    "Save name": (
        f"Renames the camera on the camera itself, up to {NAME_MAX} "
        "characters. Needs Connect."
    ),
    "Read again": (
        "Reads the device facts, the clock and the picture text from the "
        "camera again. Choices not yet saved here are replaced by the "
        "camera's values when it answers."
    ),
    "Restart camera": (
        "Restarts the camera after you confirm. The picture and recording "
        "stop for about a minute. The main window forgets where the camera "
        "points: press Connect when it is back, then Find corner."
    ),
    "Save camera details": (
        "Writes the camera's answers to its read calls to a JSON file you "
        "choose, without the serial, addresses, network names or passwords. "
        "Read the file before you share it. Nothing changes on the camera. "
        "Needs Connect."
    ),
}


class Host(Protocol):
    """What the window needs from the main viewer."""

    session: object

    def _camera_call(self, fn: Callable[[], object]) -> object: ...


def _status_text(exc: BaseException) -> str:
    from mipc_local.app import _status_text as viewer_text

    return viewer_text(exc)


class SettingsWindow:
    def __init__(
        self,
        master: tk.Misc,
        host: Host,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.host = host
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._overlay: Overlay | None = None
        self.window = tk.Toplevel(master)
        self.window.title("Camera settings")
        self.window.transient(master)
        self.window.columnconfigure(0, weight=1)
        self.facts = tk.StringVar(value="")
        self.clock = tk.StringVar(value="")
        self.overlay_note = tk.StringVar(value="")
        self.show_date = tk.BooleanVar(value=False)
        self.show_time = tk.BooleanVar(value=False)
        self.hour12 = tk.BooleanVar(value=False)
        self.weekday = tk.BooleanVar(value=False)
        self.text_on = tk.BooleanVar(value=False)
        self.text = tk.StringVar(value="")
        self.name = tk.StringVar(value="")
        self.status = tk.StringVar(value="")
        self._overlay_widgets: list[ttk.Widget] = []
        self._tips: list[HoverTip] = []
        self._build()

    def _build(self) -> None:
        pad = {"padx": 10, "pady": (8, 0), "sticky": "ew"}
        device = ttk.LabelFrame(self.window, text="Device", padding=8)
        device.grid(row=0, column=0, **pad)
        ttk.Label(
            device, textvariable=self.facts, justify="left"
        ).grid(row=0, column=0, sticky="w")

        clock = ttk.LabelFrame(self.window, text="Clock", padding=8)
        clock.grid(row=1, column=0, **pad)
        clock.columnconfigure(0, weight=1)
        ttk.Label(clock, textvariable=self.clock, wraplength=380).grid(
            row=0, column=0, sticky="w"
        )
        button = ttk.Button(
            clock,
            text="Set camera clock from this PC",
            command=self.set_clock,
        )
        button.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self._tip(button, TIPS["Set camera clock from this PC"])
        ttk.Label(
            clock,
            text=(
                "The camera has no internet route, so it cannot set "
                "its own clock. Card times and the picture time follow "
                "this clock. The camera keeps its own time zone."
            ),
            wraplength=480,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        text = ttk.LabelFrame(self.window, text="Text on the picture", padding=8)
        text.grid(row=2, column=0, **pad)
        text.columnconfigure(1, weight=1)
        checks = ttk.Frame(text)
        checks.grid(row=0, column=0, columnspan=3, sticky="w")
        for column, (label, variable) in enumerate(
            (
                ("Date", self.show_date),
                ("Time", self.show_time),
                ("12-hour", self.hour12),
                ("Weekday", self.weekday),
            )
        ):
            box = ttk.Checkbutton(checks, text=label, variable=variable)
            box.grid(row=0, column=column, sticky="w", padx=(0, 10))
            self._tip(box, TIPS[label])
            self._overlay_widgets.append(box)
        shown = ttk.Checkbutton(text, text="Label", variable=self.text_on)
        shown.grid(row=1, column=0, sticky="w", pady=(4, 0))
        self._tip(shown, TIPS["Label"])
        entry = ttk.Entry(text, textvariable=self.text)
        entry.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=(4, 0))
        save = ttk.Button(text, text="Save", command=self.save_overlay)
        save.grid(row=1, column=2, sticky="e", padx=(8, 0), pady=(4, 0))
        self._tip(save, TIPS["Save picture text"])
        self._overlay_widgets.extend((shown, entry, save))
        ttk.Label(text, textvariable=self.overlay_note).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(4, 0)
        )

        name = ttk.LabelFrame(self.window, text="Camera name", padding=8)
        name.grid(row=3, column=0, **pad)
        name.columnconfigure(0, weight=1)
        ttk.Entry(name, textvariable=self.name).grid(
            row=0, column=0, sticky="ew"
        )
        button = ttk.Button(name, text="Save", command=self.save_name)
        button.grid(row=0, column=1, sticky="e", padx=(8, 0))
        self._tip(button, TIPS["Save name"])

        bottom = ttk.Frame(self.window, padding=(10, 8))
        bottom.grid(row=4, column=0, sticky="ew")
        bottom.columnconfigure(1, weight=1)
        button = ttk.Button(bottom, text="Read again", command=self.refresh)
        button.grid(row=0, column=0, sticky="w")
        self._tip(button, TIPS["Read again"])
        ttk.Label(bottom, textvariable=self.status, wraplength=320).grid(
            row=0, column=1, sticky="w", padx=8
        )
        button = ttk.Button(bottom, text="Restart camera", command=self.restart)
        button.grid(row=0, column=3, sticky="e")
        self._tip(button, TIPS["Restart camera"])
        button = ttk.Button(
            bottom, text="Save camera details", command=self.save_details
        )
        button.grid(row=0, column=2, sticky="e", padx=(0, 8))
        self._tip(button, TIPS["Save camera details"])

    def _tip(self, widget: tk.Misc, text: str) -> None:
        self._tips.append(HoverTip(widget, text))

    def _call(self, name: str, *args: object) -> object:
        session = self.host.session
        if session is None:
            raise RuntimeError("Connect first")
        method = getattr(session, name, None)
        if method is None:
            raise RuntimeError("This session cannot do that")
        return self.host._camera_call(lambda: method(*args))

    def _gone(self) -> bool:
        # The window can close while a call waits: _camera_call keeps
        # the main loop running.
        try:
            return not self.window.winfo_exists()
        except tk.TclError:
            return True

    def refresh(self) -> None:
        self.status.set("")
        try:
            device = self._call("read_device")
        except Exception as exc:
            self.facts.set(_status_text(exc))
        else:
            lines = [f"{label}: {value}" for label, value in device.facts]
            self.facts.set("\n".join(lines))
            if device.nick:
                self.name.set(device.nick)
        if self._gone():
            return
        self._read_clock()
        if self._gone():
            return
        try:
            overlay = self._call("read_overlay")
        except Exception as exc:
            self._overlay = None
            self.overlay_note.set(_status_text(exc))
            self._overlay_state(False)
        else:
            self._show_overlay(overlay)

    def _read_clock(self) -> None:
        try:
            camera = self._call("read_clock")
        except Exception as exc:
            self.clock.set(_status_text(exc))
            return
        shown = camera.strftime("%Y-%m-%d %H:%M:%S UTC")
        offset = offset_text(clock_offset(camera, self._now()))
        self.clock.set(f"Camera: {shown}. {offset}.")

    def _overlay_state(self, enabled: bool) -> None:
        if self._gone():
            return
        state = ["!disabled"] if enabled else ["disabled"]
        for widget in self._overlay_widgets:
            widget.state(state)

    def _show_overlay(self, overlay: Overlay) -> None:
        self._overlay = overlay
        self.show_date.set(overlay.date)
        self.show_time.set(overlay.time)
        self.hour12.set(overlay.hour12)
        self.weekday.set(overlay.weekday)
        self.text_on.set(overlay.text_on)
        self.text.set(overlay.text)
        self.overlay_note.set(
            f"Label up to {OVERLAY_TEXT_MAX} characters. "
            "The date format stays as the camera has it."
        )
        self._overlay_state(True)

    def set_clock(self) -> None:
        session = self.host.session
        if session is None:
            self.status.set("Connect first")
            return
        now = self._now
        try:
            # Read the time inside the call: Watch or Copy can hold the
            # camera for a few seconds before this request goes out.
            self.host._camera_call(lambda: session.set_clock(now()))
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        self._read_clock()
        self.status.set("Clock set")

    def save_overlay(self) -> None:
        current = self._overlay
        if current is None:
            self.status.set("Read the picture text first")
            return
        chosen = Overlay(
            date=bool(self.show_date.get()),
            time=bool(self.show_time.get()),
            hour12=bool(self.hour12.get()),
            weekday=bool(self.weekday.get()),
            text_on=bool(self.text_on.get()),
            text=self.text.get(),
            raw=current.raw,
        )
        try:
            self._call("set_overlay", chosen)
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        self._overlay = chosen
        self.status.set("Picture text saved")

    def save_name(self) -> None:
        name = self.name.get()
        if len(name.strip()) > NAME_MAX:
            self.status.set(f"Camera name must be at most {NAME_MAX} characters")
            return
        try:
            self._call("set_name", name)
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        self.status.set("Name saved")

    def save_details(self) -> None:
        if self.host.session is None:
            self.status.set("Connect first")
            return
        path = filedialog.asksaveasfilename(
            parent=self.window,
            title="Save camera details",
            defaultextension=".json",
            initialfile="camera-details.json",
            filetypes=[("JSON", "*.json")],
        )
        if not path:
            self.status.set("Save cancelled")
            return
        try:
            details = self._call("read_details")
            text = json.dumps(details, indent=2, sort_keys=True) + "\n"
            Path(path).write_text(text, encoding="utf-8")
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        self.status.set(
            "Details saved without the serial, addresses or passwords. "
            "Read the file before you share it."
        )

    def restart(self) -> None:
        if self.host.session is None:
            self.status.set("Connect first")
            return
        allowed = messagebox.askokcancel(
            "Restart camera",
            "Restart the camera? The picture and recording stop for "
            "about a minute.",
            parent=self.window,
        )
        if not allowed:
            self.status.set("Restart cancelled")
            return
        # The main window forgets where the camera points, as its own
        # Restart does (#142).
        restarting = getattr(self.host, "camera_restarting", None)
        restarted = getattr(self.host, "camera_restarted", None)
        if callable(restarting):
            restarting()
        try:
            self._call("restart")
        except HardwareError as exc:
            # The camera answered and refused: it is not restarting.
            self.status.set(_status_text(exc))
            return
        except Exception as exc:
            # A camera that restarts at once can drop the answer.
            if callable(restarted):
                restarted()
            self.status.set(f"{RESTART_NOTE} ({_status_text(exc)})")
            return
        if callable(restarted):
            restarted()
        self.status.set(RESTART_NOTE)
