"""Local window for one MIPC camera. No vendor account and no cloud address."""

import contextlib
import dataclasses
import hmac
import io
import math
import re
import statistics
import threading
import time
import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar
from tkinter import filedialog, messagebox, ttk

from mipc_local.archive import FOOTAGE
from mipc_local.config import (
    brighten,
    browser_lan,
    config_path,
    copy_enabled,
    default_sliders,
    footage_choice,
    load_config,
    motion_alert,
    motion_zones,
    picture_choice,
    picture_only,
    save_config,
    segment_choice,
    motor_speed,
    move_step,
    frame_rate_first,
    night_by_pc,
    night_levels,
    pan_range,
    stored_spots,
    view_scale,
    slider_values,
    window_size,
)
from mipc_local.hardware import (
    POSITION_SLOTS,
    ImageSetup,
    MiscSetup,
    SpeakerSetup,
    disk_text,
    flicker_label,
    flicker_value,
    level,
    night_mode,
)
from mipc_local.aim import (
    CAL_MAX_STEPS,
    CAL_STEP,
    HOME_RAISE,
    MOVE_STEPS,
    STEP_X,
    STEP_Y,
    Aim,
    split,
    steps_to,
)
from mipc_local.play import (
    ShareMeter,
    ZONE_COLUMNS,
    ZONE_ROWS,
    MotionAlert,
    MotionMeter,
    zone_at,
)
from mipc_local.motionlog import MotionLog
from mipc_local.night import PROBE_LOOK_S, NightKeeper, SwitchSettle, levels_from_dark
from mipc_local.session import Session
from mipc_local.fill import Room, grey as fill_grey
from mipc_local.lead import Lead, TurnTimer
from mipc_local.tips import HoverTip
from mipc_local.vision import (
    MAX_DX,
    MAX_DY,
    THUMB,
    lead_thumb,
    measure_shift,
    subpixel,
    thumb,
)

_T = TypeVar("_T")

# A failed frame waits this long, then Watch tries again.
# A good frame does not wait. The camera, not this gap, sets the pace.
WATCH_RETRY_S = 0.4
# The camera keeps a stream after the reader exits. A new open at 12
# seconds was refused. Fifteen quiet seconds worked. A refused open
# can extend the wait, so Watch does not open again during this gap.
STREAM_HOLD_S = 15
# A history open 3 seconds after the live reader exited stayed up.
# That open still sent no picture. Live Watch keeps STREAM_HOLD_S.
CARD_HOLD_S = 3
DEFAULT_WINDOW = "1000x700"
# Directions; a move is the chosen step that way (Move step, #133).
ARROW_MOVES = {
    "Up": (0, 1),
    "Down": (0, -1),
    "Left": (-1, 0),
    "Right": (1, 0),
    # Diagonals: Home, Page Up, End, Page Down, as on the number pad with
    # Num Lock off; with it on, the pad's own keys (#207).
    "Home": (-1, 1),
    "Prior": (1, 1),
    "End": (-1, -1),
    "Next": (1, -1),
    "KP_7": (-1, 1),
    "KP_8": (0, 1),
    "KP_9": (1, 1),
    "KP_4": (-1, 0),
    "KP_6": (1, 0),
    "KP_1": (-1, -1),
    "KP_2": (0, -1),
    "KP_3": (1, -1),
}
# Windows key codes of the number pad keys (VK_NUMPAD1 to 9, not 5).
NUMBER_PAD = {
    0x67: (-1, 1),
    0x68: (0, 1),
    0x69: (1, 1),
    0x64: (-1, 0),
    0x66: (1, 0),
    0x61: (-1, -1),
    0x62: (0, -1),
    0x63: (1, -1),
}
# Arrow keys keep their usual job inside these.
TYPING_WIDGETS = (
    tk.Entry,
    ttk.Entry,
    ttk.Combobox,
    ttk.Scale,
    tk.Scale,
    ttk.Spinbox,
    tk.Listbox,
    tk.Text,
    ttk.Treeview,
    ttk.Radiobutton,
)
STAGE_W = 960
STAGE_H = 540
SD_HELP = (
    "Record replaces the oldest when full. Format erases "
    "the card and cannot be undone. Repair keeps the video. "
    "Format and Repair may restart the camera. Unmount stops "
    "until Mount. No orange on a continuous record. "
    "No debounce, PIR, or alarm jack."
)
# What every move button and arrow key does besides its own direction
# (#212, #217, #224).
MOVE_NOTE = (
    " It moves on press, not release. With Watch on and the picture scale "
    "from Measure range, the picture slides at once by the turn to come (at "
    "most 0.4 of the picture, and not while Edit zones is ticked), then the "
    "camera's own picture, about 0.5 s behind, takes over. On each axis that "
    "turns back the other way, a press adds 2 steps of pan or 3 of tilt for "
    "the gears' play, so it turns about what was asked."
)
# The diagonal buttons: row, column in the pad, text, tip, and the move.
DIAGONALS = (
    (0, 0, "Up-left", "Up and left together, one Step each way. The Home key does the same. Needs Connect." + MOVE_NOTE, -1, 1),
    (0, 2, "Up-right", "Up and right together, one Step each way. The Page Up key does the same. Needs Connect." + MOVE_NOTE, 1, 1),
    (2, 0, "Down-left", "Down and left together, one Step each way. The End key does the same. Needs Connect." + MOVE_NOTE, -1, -1),
    (2, 2, "Down-right", "Down and right together, one Step each way. The Page Down key does the same. Needs Connect." + MOVE_NOTE, 1, -1),
)
# What each control does, shown while the pointer rests on it (#169,
# #213). The browser page keeps SD_HELP as a line: a phone has no hover.
TIPS = {
    "Connect": (
        "Signs in to the camera at the IP address with its own Username and "
        "Password: no vendor account. Then it reads the camera's settings "
        "into Hardware, sets the camera's sliders to the levels kept on this "
        "PC, and opens the live picture if Watch is ticked. When this PC "
        "keeps no levels yet, the defaults are kept and sent to the camera, "
        "replacing its own picture, microphone, speaker and sensitivity "
        "levels. Each Connect also ends Patrol, signs out browser pages, and "
        "forgets where the camera points: Find corner or Calibrate again "
        "before Store. The address and username are kept on this PC; the "
        "password is not. Return in Password does the same."
    ),
    "Settings": (
        "Opens the camera settings window: model and firmware, the camera "
        "clock, the text drawn on the picture, the camera name, Restart and "
        "Save camera details. Needs Connect."
    ),
    "Browser page": (
        "This window serves a browser page on port 8780, signed in to the "
        "same camera session. Unticked, only this PC can open it. Ticked, a "
        "phone or another device on your network can. The page is plain "
        "HTTP, so the password crosses the network unencrypted. Every "
        "browser signs in again after a change. Kept for the next start; "
        "nothing changes on the camera."
    ),
    "Snapshot": (
        "Asks the camera for one JPEG picture and shows it here. Needs "
        "Connect. Save then writes it to a file. With Watch on, the next "
        "live picture replaces it on screen. Nothing changes on the camera."
    ),
    "Save": (
        "Writes the last JPEG picture from the camera, such as a Snapshot, "
        "to a .jpg file you choose on this PC. Take a Snapshot first. "
        "Brighten and the zoom in this window do not change the file."
    ),
    "Watch": (
        "Shows the camera's live picture while ticked. Needs Connect; it is "
        "ticked at start, so Connect opens the picture. Motion alert, PC "
        "night vision, Set dark level, Measure range and the view match "
        "after Go all work from this picture. With Copy to this PC on, the "
        "copy comes from the same stream. Nothing changes on the camera."
    ),
    "Footage": (
        "Opens the Footage window: the copies Copy to this PC saved in the "
        "Folder, one day at a time on a bar, with the motion this app saw "
        "in orange. It plays the copies on this PC, not the SD card, and "
        "does not need Connect."
    ),
    "Go": (
        "Turns the camera to stored position {slot}, counted from the corner "
        "on this PC. When where it points is not known, it finds the corner "
        "first. With Watch on, it then makes up to three small corrections "
        "until the view matches the picture stored with the position; a "
        "correction that turns an axis back adds the gears' play. When "
        "two Gos in a row from a confirmed place need the same correction "
        "(Track off), the corrected place is kept as the stored position. "
        "Once three flat moves of 100 pan steps or more have been seen (Watch "
        "on, after Measure range), they set the pan speed, kept on this PC; "
        "it is usually faster than Measure range's, so later Gos wait less. "
        "Needs Connect and Store first. A Go by hand ends Patrol."
    ),
    "Store": (
        "Opens a list: store this view as position 1 to 4, or Measure "
        "range. A position is the steps counted from the corner, kept on "
        "this PC, with a small picture of the view when Watch is on (without "
        "it, Go cannot correct the view there); the camera keeps none. "
        "Storing needs Connect, the camera still, and Find corner or "
        "Calibrate first. Measure range finds each stop in the picture: it "
        "needs Watch on and takes a few minutes."
    ),
    "Patrol": (
        "Goes to each stored position in turn and stays 20 seconds after it "
        "arrives, until you untick it. Needs Connect and two or more stored "
        "positions. It runs on this PC: the camera's own patrol is not "
        "used. A move by hand, a Go or Stop ends it, and it is off after "
        "each Connect."
    ),
    "Find corner": (
        "Turns down and left in one move longer than the whole range, so the "
        "motor runs out against the mechanical stops. There the count is "
        "0, 0; then it raises the view. Needs Connect, not the picture. Use "
        "it before Store, and after a restart or a Stop. Ends Patrol."
    ),
    "Calibrate": (
        "Does what Find corner does, then turns to the middle of the pan "
        "range Measure range found; without one it stays at the left stop. "
        "The pan range, picture scale and motor speed measured before are "
        "kept. Needs Connect, not the picture. Ends Patrol."
    ),
    "Home": (
        "Turns to the middle of the pan range, at the height of the highest "
        "stored position. Needs Connect and the pan range from Measure "
        "range (under Store). When where the camera points is not known, "
        "it finds the corner first. Ends Patrol."
    ),
    "Restart": (
        "Restarts the camera after you confirm. It turns through its range "
        "as it starts, and the picture and recording stop for about a "
        "minute. Where it points is then not known: press Connect when it "
        "is back, then Find corner. Needs Connect."
    ),
    "Up": (
        "Tilts the camera up by one Step, set on the upright slider beside the arrows. "
        "The Up arrow key does the same when no text field has focus. Needs "
        "Connect. A move by hand ends a Go or Patrol on its way."
        + MOVE_NOTE
    ),
    "Down": (
        "Tilts the camera down by one Step, set on the upright slider beside the arrows. "
        "The Down arrow key does the same when no text field has focus. "
        "Needs Connect. A move by hand ends a Go or Patrol on its way."
        + MOVE_NOTE
    ),
    "Left": (
        "Pans the camera left by one Step, set on the upright slider beside the arrows. "
        "The Left arrow key does the same when no text field has focus. "
        "Needs Connect. A move by hand ends a Go or Patrol on its way."
        + MOVE_NOTE
    ),
    "Right": (
        "Pans the camera right by one Step, set on the upright slider beside the arrows. "
        "The Right arrow key does the same when no text field has focus. "
        "Needs Connect. A move by hand ends a Go or Patrol on its way."
        + MOVE_NOTE
    ),
    "Step": (
        "How far one arrow press or move button turns the camera: 5 to 80 "
        "motor steps, in fives. Kept on this PC for the next start; nothing "
        "is sent to the camera until you move it. When you let go, the "
        "arrow keys move the camera again."
    ),
    "Set password": (
        "Changes the camera's own login password to New password; Confirm "
        "must match. Needs Connect. The current password is the one in "
        "Password, or the one Connect used. The next Connect needs the new "
        "password. Browsers on the browser page are signed out. No password "
        "is stored on this PC."
    ),
    "Picture only": (
        "Hides the control panels so the picture fills the window. "
        "Double-click the picture or press Esc to show them again. Kept for "
        "the next start. Nothing changes on the camera."
    ),
    "Motion alert": (
        "Beeps on this PC and shows the time in the title when the live "
        "picture changes enough to draw the motion box, at most once in 30 "
        "seconds. Needs Watch on. Marked zones do not count. Kept for the "
        "next start. Nothing is sent to the camera."
    ),
    "Edit zones": (
        "While ticked, drag on the picture to mark the parts motion ignores, "
        "such as a window or a TV. A drag that starts on a mark clears "
        "marks, and Delete clears them all. The zones are kept in the "
        "settings on this PC; the camera's own motion detection is not "
        "changed. They belong to the picture: after a pan, mark them again."
    ),
    "Brighten": (
        "Brightens a dark picture in this window and on the browser page "
        "only. Motion, snapshots, Save and the copies keep the camera's own "
        "picture. Kept for the next start. Nothing is sent to the camera."
    ),
    "Auto": (
        "Night vision as the camera's own light sensor decides. On this "
        "camera it turns night vision on in a lit room. Sent to the camera "
        "at once; needs Connect."
    ),
    "PC": (
        "This PC decides night vision from the live picture and sends each "
        "switch to the camera. Needs Connect, Watch on and this window "
        "open: when it closes, the camera keeps the last mode. Set dark "
        "level fits it to your room. Kept for the next start."
    ),
    "Off": (
        "Night vision off: the camera stays in colour, even in the dark. "
        "Sent to the camera at once; needs Connect."
    ),
    "On": (
        "Night vision on, day and night. Sent to the camera at once; needs "
        "Connect. Night vision runs at about 15 fps against 25 in colour."
    ),
    "Frame rate first": (
        "Asks the camera to keep the frame rate up in low light rather than "
        "lower the noise. Needs Connect: it is sent only when you tick or "
        "untick it, and kept for the next start only when the camera takes "
        "it. The status line says whether the camera kept it."
    ),
    "Set dark level": (
        "Measures this room's light and makes it the level at which PC "
        "turns night vision on. Press it when the room is as dark as it gets "
        "before you want night vision. Needs Connect, Watch on and the "
        "camera still. The camera turns to colour for a few seconds. The "
        "level is kept on this PC. A room brighter than 100 is refused."
    ),
    "Flip picture": (
        "Flips the picture on the camera itself, not only in this window. "
        "Sent at once, with the 50 or 60 Hz choice; needs Connect."
    ),
    "Mute": (
        "Mutes the camera's microphone on the camera itself, whatever the "
        "Microphone level. Sent at once; needs Connect."
    ),
    "Copy to this PC": (
        "Saves the camera's live stream as video files in the Folder on "
        "this PC, one file per Increment. Copies older than 30 days are "
        "deleted, and the oldest sooner when the drive has under 20 GB "
        "free. Needs Connect and ffmpeg. With Watch on, the copy comes from "
        "the same stream, and a change restarts the picture for a few "
        "seconds. The SD card keeps its own record. Kept for the next start."
    ),
    "Folder": (
        "Chooses the folder on this PC where Copy to this PC saves video and "
        "Footage reads it. The next copy uses it. Kept for the next start."
    ),
    "Stop": (
        "Ends this move and any Patrol. A long move goes to the camera in "
        "short pieces, so it stops turning within about half a second. "
        "Where it points is not known afterwards until Find corner. Closing "
        "this window does the same."
    ),
    "Position": (
        "Where the camera points, in motor steps: pan from the left stop, "
        "tilt up from the bottom stop. While it turns, worked out from the "
        "motor speed; the picture follows a moment later. Zoom is the "
        "picture's zoom in this window: the camera has no zoom. A ? means "
        "not known until Find corner or Calibrate."
    ),
    "Record": (
        "Records to the camera's SD card all the time. When the card is "
        "full, the oldest video is replaced. The card holds one "
        "continuous record, so the camera marks no motion in it. Footage "
        "shows in orange the motion this app saw while Watch ran. "
        "Available once Connect has read the card."
    ),
    "Format": (
        "Erases everything on the SD card and prepares it for recording. "
        "This cannot be undone. The camera may restart afterwards. "
        "You are asked to confirm first."
    ),
    "Repair": (
        "Checks the SD card for errors and fixes them. The video on the "
        "card is kept. The camera may restart afterwards. "
        "You are asked to confirm first."
    ),
    "Mount": (
        "Starts using the SD card again after Unmount, so the camera can "
        "record to it."
    ),
    "Unmount": (
        "Stops using the SD card. "
        "Recording to the card stops until Mount. "
        "You are asked to confirm first."
    ),
    "Day sensitivity": (
        "How small a movement the camera's motion detection reacts to in "
        "daylight. Higher catches smaller motion; lower ignores more. "
        "It is a level, not on or off."
    ),
    "Night sensitivity": (
        "The same as Day sensitivity, for night."
    ),
    "Track": (
        "When the camera sees motion, it turns to follow it. A turn of its "
        "own moves the camera away from where Go, Patrol and Home count "
        "it to be, so they can land off target until Find corner or "
        "Calibrate runs again."
    ),
    "Face": (
        "The camera marks faces it finds in the picture. It only finds "
        "that a face is there. It does not name a person."
    ),
    "Alarm": (
        "The camera's own alarm on motion. It can play a sound from the "
        "camera. What the alarm does stays as set in the vendor app. "
        "The camera has no debounce setting, no PIR (heat) sensor and no "
        "alarm jack: motion comes from the picture alone."
    ),
}


def _defaults_tip() -> str:
    values = ", ".join(
        f"{name.replace('_', ' ')} {value}"
        for name, value in default_sliders().items()
    )
    return (
        f"Sets every slider back to its default: {values}. "
        "Sent to the camera now, or on the next Connect."
    )


def _picture_label(name: str) -> str:
    if name == "small":
        return "Smaller"
    return "Main 1280x720"


def _picture_name(label: str) -> str:
    if label == "Smaller":
        return "small"
    return "main"


def _picture_token(label: str) -> str:
    if label == "Smaller":
        return "p1"
    return "p0"


# The signed-in camera's serial. It must not reach the status line.
_PRIVATE: set[str] = set()


def hide_in_status(value: object) -> None:
    """Refuse any later status text that contains this value.

    Values under 6 characters are skipped: they would match ordinary
    words and numbers in camera errors. A MIPC serial is longer.
    """
    if isinstance(value, str) and len(value.strip()) >= 6:
        _PRIVATE.add(value.strip().lower())


def _transport_text(exc: BaseException) -> str | None:
    """A plain kind for a request that failed on the way (#137).

    Their text carries the request URL: the camera's address and the
    session values (dsess_sn, dsess_nid). Only the kind is shown.
    """
    # A request error wrapped in another exception is still one (#125).
    seen = 0
    while not (type(exc).__module__ or "").startswith(("requests", "urllib3")):
        inner = exc.__cause__ or exc.__context__
        seen += 1
        if inner is None or seen > 5:
            return None
        exc = inner
    name = type(exc).__name__
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        return f"The camera answered HTTP {status}"
    if "Timeout" in name:
        return "The camera did not answer in time"
    if "Connection" in name:
        return "The camera could not be reached"
    return f"The camera request failed ({name})"


def position_line(at: tuple[float, float] | None, zoom: float) -> str:
    """The position readout: pan and tilt in steps, and the view's zoom."""
    if at is None:
        where = "Pan ? · Tilt ?"
    else:
        where = f"Pan {round(at[0])} · Tilt {round(at[1])}"
    return f"{where}\nZoom {zoom:g}×"


def _more(waiting: int, press: int) -> int:
    """Presses waiting on one axis: at most two more of this size."""
    if press == 0:
        return waiting
    cap = 2 * abs(press)
    return max(-cap, min(cap, waiting + press))


class RouteError(RuntimeError):
    """Why a move ended, in the viewer's own words: safe for moves.log."""


def _log_reason(exc: BaseException) -> str:
    """The reason a move ended, for moves.log (#218): the viewer's own
    words, or an OS error's text without its file name. A camera error
    carries the request URL with the address and serial, and a save error
    the user's path: those keep their kind only."""
    if isinstance(exc, RouteError):
        return _status_text(exc)
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return ""


def _status_text(exc: BaseException) -> str:
    plain = _transport_text(exc)
    if plain is not None:
        return plain
    text = " ".join(str(exc).split())
    text = re.sub(r"https?://\S+", "[camera]", text)
    text = re.sub(r"rtmp://\S+", "[camera]", text)
    # Whatever else carried a request: its address and its parameters.
    text = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?\b", "[camera]", text)
    # A camera named by host name, as requests writes it (#125).
    text = re.sub(r"host=(['\"])[^'\"]*\1", "host=[camera]", text)
    text = re.sub(r"\S*\?\S*=\S*", "[request]", text)
    lowered = text.lower()
    leaked = (
        "{" in text
        or "}" in text
        or any(value in lowered for value in _PRIVATE)
        or re.search(r"[A-Za-z0-9+/]{24,}", text) is not None
    )
    if leaked:
        return "The camera refused the request"
    return text[:300]


def notice_origin(
    parent_x: int,
    parent_y: int,
    parent_w: int,
    parent_h: int,
    width: int,
    height: int,
) -> tuple[int, int]:
    return (
        parent_x + max(0, parent_w - width) // 2,
        parent_y + max(0, parent_h - height) // 2,
    )


def center_window(window: tk.Misc, parent: tk.Misc) -> None:
    """Put window in the middle of parent, wherever parent is now."""
    try:
        window.update_idletasks()
        size = window.geometry().split("+")[0].split("x")
        width = max(int(size[0]), window.winfo_reqwidth())
        height = max(int(size[1]), window.winfo_reqheight())
        x, y = notice_origin(
            parent.winfo_rootx(),
            parent.winfo_rooty(),
            max(parent.winfo_width(), 1),
            max(parent.winfo_height(), 1),
            width,
            height,
        )
        window.geometry(f"+{x}+{y}")
    except (tk.TclError, ValueError):
        return


class _QuietNotice:
    """A notice not shown, while the window is minimized. It keeps its
    words, so a move's window can be shown on a restore (#185)."""

    def __init__(self, title: str = "", text: str = "") -> None:
        self.title = title
        self.text = text

    def set_text(self, text: str) -> None:
        self.text = text

    def close(self) -> None:
        return


class BusyNotice:
    """Small focused window. Grab so the main window cannot be clicked."""

    def __init__(
        self,
        master: tk.Misc,
        title: str,
        text: str,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        self.window = tk.Toplevel(master)
        self.window.withdraw()
        self.window.title(title)
        self.window.transient(master)
        self.window.resizable(False, False)
        # With a Stop button, closing the window stops the action too.
        self.window.protocol("WM_DELETE_WINDOW", on_stop or self._ignore)
        self.message = tk.StringVar(value=text)
        ttk.Label(
            self.window,
            textvariable=self.message,
            wraplength=280,
            padding=18,
            justify="center",
        ).grid(row=0, column=0)
        if on_stop is not None:
            stop = ttk.Button(self.window, text="Stop", command=on_stop)
            stop.grid(row=1, column=0, pady=(0, 14))
            HoverTip(stop, TIPS["Stop"])
        self.window.update_idletasks()
        width = max(self.window.winfo_reqwidth(), 260)
        height = max(self.window.winfo_reqheight(), 90)
        origin = notice_origin(
            master.winfo_rootx(),
            master.winfo_rooty(),
            max(master.winfo_width(), 1),
            max(master.winfo_height(), 1),
            width,
            height,
        )
        placed = f"{width}x{height}+{origin[0]}+{origin[1]}"
        self.window.geometry(placed)
        self.window.deiconify()
        self.window.lift()
        try:
            self.window.grab_set()
            self.window.focus_set()
        except tk.TclError:
            return

    def set_text(self, text: str) -> None:
        self.message.set(text)
        try:
            self.window.update_idletasks()
        except tk.TclError:
            return

    def close(self) -> None:
        try:
            # Only its own grab: another notice may hold it now.
            if self.window.grab_status():
                self.window.grab_release()
        except tk.TclError:
            pass
        try:
            self.window.destroy()
        except tk.TclError:
            return

    def regrab(self) -> None:
        try:
            self.window.grab_set()
        except tk.TclError:
            return

    def _ignore(self) -> None:
        return


def watch_wait(failed: bool) -> float:
    if failed:
        return WATCH_RETRY_S
    return 0.0


def use_copy(asked: bool, copy_failed: bool) -> bool:
    # A failed file split must not open another reader in the same breath.
    if copy_failed:
        return False
    return asked


def parse_ping(text: str) -> int | None:
    match = re.search(r"time([<=])\s*(\d+)\s*ms", text, re.IGNORECASE)
    if match is None:
        return None
    number = int(match.group(2))
    if match.group(1) == "<":
        return 0
    return number


def ping_once(
    host: str, runner: Callable[[str], str] | None = None
) -> int | None:
    from mipc_local.guard import LanOnlyError, assert_lan_host

    if runner is None:
        runner = _ping_run
    try:
        assert_lan_host(host)
    except LanOnlyError:
        return None
    if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", host) is None:
        return None
    text = runner(host)
    if not isinstance(text, str):
        return None
    return parse_ping(text)


def _ping_run(host: str) -> str:
    import os
    import subprocess

    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW
    try:
        done = subprocess.run(
            ["ping", "-n", "1", "-w", "1000", host],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=flags,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout


class Pace:
    """Live rate over 1 second, and a steadier rate over 5 seconds."""

    def __init__(self) -> None:
        self.times: list[float] = []

    def reset(self) -> None:
        self.times.clear()

    def add(self, now: float) -> tuple[float, float]:
        self.times.append(now)
        start = now - 5.0
        while self.times and self.times[0] < start:
            del self.times[0]
        return _rate(self.times, now, 1.0), _rate(self.times, now, 5.0)


def _rate(times: list[float], now: float, window: float) -> float:
    recent = [item for item in times if item >= now - window]
    if len(recent) < 2:
        return 0.0
    span = recent[-1] - recent[0]
    if span <= 0:
        return 0.0
    return (len(recent) - 1) / span


class _SpanSource:
    """Read the record list on the same lock as the other camera calls."""

    def __init__(self, viewer: "Viewer") -> None:
        self._viewer = viewer

    def record_spans(
        self, start_seconds: float, end_seconds: float
    ) -> dict[str, object]:
        session = self._viewer.session
        if session is None or not hasattr(session, "record_spans"):
            raise RuntimeError("Connect first")
        with self._viewer._camera:
            return session.record_spans(start_seconds, end_seconds)

    def replay_url(self, cid: object, sid: object) -> str:
        session = self._viewer.session
        if session is None or not hasattr(session, "replay_url"):
            raise RuntimeError("Connect first")
        with self._viewer._camera:
            return session.replay_url(cid, sid)

    def connected(self) -> bool:
        session = self._viewer.session
        return session is not None and hasattr(session, "record_spans")


def watch_status(
    live: float,
    average: float,
    ping_ms: int | None,
    copy_paused: bool,
    ping_known: bool = False,
    motion: int | None = None,
    last_motion: str = "",
    zoom: float = 1.0,
    editing: bool = False,
    zones: int = 0,
) -> str:
    if live <= 0 and average <= 0:
        text = "Watching"
    else:
        text = f"Watching {live:.1f} fps, 5s {average:.1f}"
    if ping_known and ping_ms is None:
        text += ", ping --"
    elif ping_ms is not None:
        text += f", ping {ping_ms} ms"
    if copy_paused:
        text += ", copy paused"
    if motion is not None:
        from mipc_local.play import motion_word

        text += ", sampled " + motion_word(motion)
    if last_motion:
        text += f", last motion {last_motion}"
    if zoom > 1:
        text += f", zoom {zoom:g}x"
    if editing:
        text += ". " + ZONE_HINT
    elif zones:
        # Zones are hidden unless edited: say that some are in use.
        text += f", {zones} zones ignored"
    return text


def stored_list(spots: dict[int, tuple[int, int]]) -> str:
    return ", ".join(str(n) for n in sorted(spots)) or "none"


# When the SD card is read again after a card command, in ms.
DISK_REREAD_MS = (3000, 30000)

# Frames measured, one a second, for Set dark level; seconds without a
# new frame before it gives up; and the brightest room it takes as dark
# (a lit room read 110 to 124 on the owner's camera).
DARK_SAMPLES = 3
DARK_MISSES = 5
DARK_MAX = 100

# How often the picture's brightness is measured for night vision.
NIGHT_CHECK_S = 2.0
# After a failed night vision send, wait this long before the next try.
NIGHT_RETRY_S = 30.0
# After a night vision switch the picture changes on its own: no motion
# alert until it has taken the switch and settled, this long at most.
NIGHT_QUIET_S = 8.0
# A look in colour is checked this often, and a switch's picture
# sampled this often while it settles (#195).
LOOK_CHECK_S = 0.25
SWITCH_SAMPLE_S = 0.1


def picture_levels(image: "Image.Image") -> tuple[int, int]:
    """The darkest and lightest levels, the outer half percent let go:
    the camera's white date line does not count."""
    shades = image.reduce(8).convert("L").histogram()
    cut = sum(shades) * BRIGHTEN_CUT
    low, seen = 0, 0
    while low < 255 and seen + shades[low] <= cut:
        seen += shades[low]
        low += 1
    high, seen = 255, 0
    while high > low and seen + shades[high] <= cut:
        seen += shades[high]
        high -= 1
    return low, high


def stretch_levels(image: "Image.Image", low: float, high: float) -> "Image.Image":
    """The picture with low..high spread toward 0..255, for the screen (#201).

    No level is shown darker than the camera sent it. The stretch is at
    most BRIGHTEN_MAX times (more lifts the noise), keeps the levels where
    they sit in the range when capped (black stays dark, a bright picture
    bright), and fades in: from nothing at BRIGHTEN_FROM times or a span
    of BRIGHTEN_MIN_SPAN, to full at BRIGHTEN_FULL or twice that span, so
    a small change in the picture never switches it on at once (#202 review).
    """
    span = high - low
    if span <= BRIGHTEN_MIN_SPAN or span >= 255:
        return image
    full = 255 / span
    weight = min(
        1.0,
        max(0.0, (full - BRIGHTEN_FROM) / (BRIGHTEN_FULL - BRIGHTEN_FROM)),
        (span - BRIGHTEN_MIN_SPAN) / BRIGHTEN_MIN_SPAN,
    )
    gain = 1 + (min(BRIGHTEN_MAX, full) - 1) * weight
    if gain <= 1.001:
        return image
    offset = (255 - span * gain) * low / (255 - span)
    table = [
        min(255, max(value, round((value - low) * gain + offset)))
        for value in range(256)
    ]
    return image.point(table * 3)


def brighten_picture(image: "Image.Image") -> "Image.Image":
    """One picture brightened on its own levels."""
    return stretch_levels(image, *picture_levels(image))


class Brightener:
    """Brighten for a stream of frames: the levels follow the pictures
    smoothly, so a bright thing coming into view does not pump the rest
    of the picture up and down from frame to frame (#202 review)."""

    def __init__(self) -> None:
        self.low: float | None = None
        self.high: float | None = None
        self.at = 0.0

    def reset(self) -> None:
        """The next picture's own levels: the scene changed at once."""
        self.low = self.high = None

    def apply(self, image: "Image.Image", now: float) -> "Image.Image":
        low, high = picture_levels(image)
        if self.low is None or self.high is None:
            self.low, self.high = float(low), float(high)
        else:
            # Timed, not counted in frames: after a pause (a snapshot,
            # Watch again, a new camera) the new picture's levels count
            # at once (#202 review).
            share = 1 - math.exp(-max(0.0, now - self.at) / BRIGHTEN_FOLLOW_S)
            self.low += (low - self.low) * share
            self.high += (high - self.high) * share
        self.at = now
        return stretch_levels(image, self.low, self.high)


def picture_brightness(data: bytes, width: int, height: int) -> float | None:
    """Mean brightness 0 to 255 of a frame, from a small copy of it, or
    None for a frame that cannot be read."""
    from PIL import Image, ImageStat

    try:
        small = Image.frombytes("RGB", (width, height), data).convert("L").resize((32, 18))
    except ValueError:
        return None
    return float(ImageStat.Stat(small).mean[0])


# Brighten (#201): half a percent let go at each end, at most 3 times the
# contrast, nothing for a view under 8 levels or one already near full.
BRIGHTEN_CUT = 0.005
BRIGHTEN_MAX = 3.0
BRIGHTEN_MIN_SPAN = 8
BRIGHTEN_FROM = 1.1
BRIGHTEN_FULL = 1.5
# The levels follow the picture with this time constant: nine tenths of a
# change in 1.5 s, a tenth a frame at 15 fps, so a bright thing coming
# into view moves the rest of the picture a few levels a frame.
BRIGHTEN_FOLLOW_S = 0.65

# A message other than the Watch line stays this long while Watch runs.
NOTICE_S = 8.0

# Patrol stays this long at each stored position.
PATROL_DWELL_MS = 20_000

# A move waits for the picture to settle: at least SETTLE_MIN_S for
# the picture lag, then SETTLE_STILL_S without motion, at most
# SETTLE_MAX_S. Without live frames it waits BLIND_WAIT_S (#133).
SETTLE_POLL_MS = 200
# Allow the picture's delay, so a lagging picture is not read as still,
# and a step's motor time while the speed is not yet known (Measure range):
# a step shows 0.2 to 0.4 s after the send since #258, but a floor this
# low is what keeps an unknown speed's steps from queueing (#270).
SETTLE_MIN_S = 3.0
# The meter holds a change for up to 1.5 s after it ends, so a quiet
# meter is already a second of stillness: a short look more is enough.
# A move the picture has shown waits SEEN_MIN_S at least (#193).
SETTLE_STILL_S = 0.3
SEEN_MIN_S = 1.0
# The camera's picture shows a turn this long after the motor, with room
# to spare: moves.log first= 0.2 to 0.4 s since #258, 1.0 to 1.4 s before
# (#270). A long move's least wait covers it:
# once the pan speed is right, the motor time alone ends before the
# picture does, and a plain view would be judged on a picture that still
# turns (#221 review).
PICTURE_LAG_S = 0.5
# A small correction is done when the picture shows its shift to within
# STEP_DONE_SHARE of it (STEP_DONE_PX at least), steady to STEP_STEADY_PX
# between two looks (#207). One step is 1.2 thumbnail px on the owner's
# camera; a still view jitters about 0.06. A Go's long move still waits
# its motor time: ending it on the meter alone sent corrections while the
# camera turned (#208 review); the logged first= and took= are for that.
STEP_DONE_PX = 0.25
STEP_DONE_SHARE = 0.35
STEP_STEADY_PX = 0.3
# The position readout follows a turn this often.
TURN_TICK_MS = 150
# The shown picture moves ahead of a press this often while the motor
# turns (#211): about one screen refresh, so it slides rather than steps.
# Then frames move it, and a slower tick only ends a lead never shown.
LEAD_TICK_MS = 16
LEAD_IDLE_MS = 100
# While a camera request runs, the window draws this often: a press's
# slide runs during its own send, and at 20 ms (31 ms on Windows' timer)
# it was drawn in 2 or 3 hops (#253).
CALL_DRAW_S = 0.005
# Frames reach the PC unevenly, though the camera takes them evenly: at
# rest about 55 ms apart, with a gap of 100 ms or more every few frames
# (#245). Shown as they come, a turn speeds up and stalls. A frame is shown
# no sooner than one frame interval after the last, at the stream's own
# rate, and at most one waits, so none is shown more than an interval late.
EVEN_SLOWEST_FPS = 5.0
EVEN_NOW_S = 0.002
# At most this share of the shown picture is moved ahead: a long press
# would otherwise slide it out of the window.
LEAD_MOST = 0.4
# The room around the picture is kept from a frame shown at rest this often:
# a picture moved ahead shows the room at its edge, not the background, where
# the camera looked before (#288).
ROOM_EVERY_S = 0.5
# ... once the motor is done by its timing, this long since, and no lead
# runs: a lead ends only when the picture shows the whole turn. Not
# SETTLE_MIN_S: a press within it would find no view kept to start from.
ROOM_SETTLE_S = 0.5
# The strip beside a moved picture is drawn in steps of this share of the
# picture, as deep as it moved (#290 review).
FILL_STEP = 0.05
# Arrow presses go out while the camera has at most this much turning
# queued; later ones wait and are checked every HAND_POLL_MS (#193).
HAND_AHEAD_S = 0.4
# The camera answers a move in 0.1 to 0.25 s, some late, 0.65 to 3 s, and
# holds such a move unturned until it answers (#274): a hand move answered
# later than this is led from its answer (#287 review).
LATE_ANSWER_S = 0.5
HAND_POLL_MS = 50
# A move button held down keeps moving, as a held arrow key does. After
# HOLD_START_MS, looked at every HOLD_POLL_MS: once the camera has under
# HOLD_REFILL_S of turning queued at the motor's speed, a piece of at least
# HOLD_PIECE_LEAST steps tops it up to HOLD_QUEUE_S, one send at a time.
# The camera turns without stopping, if the speed is right (#280), and
# stops about a quarter second after the release. A Step every
# HOLD_EVERY_MS left it stopping between the sends: 52-58 steps/s against
# 64-70 on a Go (#278). Without a speed a Step goes out every HOLD_EVERY_MS
# as before, and presses wait behind HAND_AHEAD_S (#257).
HOLD_START_MS = 400
HOLD_EVERY_MS = 80
HOLD_POLL_MS = 20
HOLD_REFILL_S = 0.15
HOLD_QUEUE_S = 0.25
HOLD_PIECE_LEAST = 5
# A hold's pieces of about 9 steps turn slower than a long move's of about
# 21: on the owner's camera 61-63 steps/s against 74 (stored 70, the cap)
# for Calibrate's middle the same minute. Timed at the stored speed the
# queue grew: the camera turned on 0.33 s after a 2.2 s hold and 0.60 s
# after a 3.7 s one, and the lead slid the picture ahead of it. Held moves
# are timed at this share of the stored speed (#282).
HOLD_SPEED_SHARE = 0.87
# After about a minute without a request the camera takes 0.77 to 0.85 s
# to answer the next one, against 0.11 s: a press then starts the camera
# that much later (idle 45 s was still quick, 64.6 s slow). The ping
# thread sends a small read once no request has gone out for this long
# (#252).
KEEP_AWAKE_S = 30.0
# A press that turns an axis back the other way first takes up play in
# the gears. Footage of the owner's presses (2026-12-08) lost 0 to 4
# steps on such a press, median 2.3 pan and 3.0 tilt (twice a diagonal's
# whole 5 tilt steps); a press the same way as the last move turned in
# full (#203). A hand press or a Go's correction that reverses an axis
# adds this many steps on it, so it turns about what was asked.
SLACK_STEPS = (2, 3)
# The count takes a press's pan as the picture showed it when it is off by
# a whole step or more, but by no more than HANDS_FIX_STEPS or
# HANDS_FIX_SHARE of the press: 2026-12-09, 5-step presses turned 3.8 to
# 6.0 steps and 20-step ones 17.3 to 21.3 (#265). A reading more than
# HANDS_FIX_ASIDE steps off on the tilt, when only pan was pressed, is the
# room, not the turn.
HANDS_FIX_STEPS = 3
HANDS_FIX_SHARE = 0.35
HANDS_FIX_ASIDE = 1.5
# After the last hand press stops turning, its picture shows by then: the
# camera's picture runs 0.2 to 0.4 s behind since #258, and a press's view
# is filled in about 0.64 s (#270).
HANDS_SETTLE_S = 1.0
SETTLE_MAX_S = 8.0
BLIND_WAIT_S = 4.0
# A seek step waits this long for a stalled picture before it gives up:
# the stream stopped for 1.8 s at 2026-12-08 22:07:04 and ended a Measure
# range (#218). Under STALE_S, so the share meter keeps the frame from
# before the stall and the step's motion still shows when it comes back.
SEEK_STALL_S = 3.0
# Out steps this large together must show in the picture, or the
# Go reports that the camera did not move (#142).
MOVED_UNITS = 30
# The corner without the picture (#209): one move down and left, longer
# than both ranges. The stops are mechanical; the motor runs out the rest
# of the move against them, as the camera does itself when it starts.
# Then the view is raised; Calibrate also goes to the middle.
CORNER_PLAN = ("home", "raise")
CALIBRATE_PLAN = ("home", "raise", "middle")
# Measure range (under Store) still finds each stop in the picture, and
# with it the pan range, the picture scale and the motor speed.
MEASURE_PLAN = (
    "seek_down",
    "raise",
    "seek_left",
    "seek_right",
    "middle",
)
# The home move: the pan range plus HOME_MARGIN (HOME_PAN when no range is
# known), and HOME_TILT down: the owner's camera stops turning about 183
# steps up. It is timed at the measured speed, or HOME_SPEED, slow so the
# wait errs long (a turn cut short would queue the next move), HOME_WAIT_SHARE over, plus HOME_WAIT_EXTRA_S.
# The motor runs the whole move out against the stops: its 734-step line
# takes 11.8 s at 62 steps/s. Timed at the speed measured stop to stop
# (#280), 15 % over covers a stored speed at the cap of 70 against the
# slowest measured, 61.2, where 1.25 x the old low speed plus 1.5 s waited
# 18 s.
# HOME_PAN is over 3 x HOME_TILT by more than a step for each piece the
# move goes out in, so the line and every piece are flatter than one tilt
# step in three (PAN_TILT_RATIO). A steeper line turns at the tilt's speed,
# and so did the (9, 3) pieces of (600, 220), exactly one in three; that
# line kept the camera at the stops 25 s after it got there (#244).
HOME_PAN = 700
HOME_MARGIN = 60
HOME_TILT = 220
HOME_SPEED = (20.0, 12.0)
HOME_WAIT_SHARE = 1.15
HOME_WAIT_EXTRA_S = 0.5
# The pan and tilt speeds every move is sent with are 48 and 16 (#210).
PAN_TILT_RATIO = 3
# The pan speed from long flat Go moves (#220): Measure range's 40-step
# sweep steps last about 0.5 s, so their spans are mostly the meter's
# hold and the speed came out at 43 steps/s against about 73 in footage.
# A move this long, its span less 0.5 s, gives 61-79 (median 67): still
# a little low, so waits err long. The median of the last few is used.
SPEED_FROM_STEPS = 100
SPEED_SEEN = 7
SPEED_LEAST_SEEN = 3
SPEED_RANGE = (20.0, 90.0)
# Never above this, so waits keep erring long: one long move read up to
# 89 steps/s by the share meter (#221 review). Timed stop to stop, long
# pans run 62-69 (#280).
PAN_MOST = 70.0
# The camera has no stop: a move sent runs its whole length. So a route
# move of more than FEED_LONGEST_S goes out in pieces of about
# FEED_PIECE_S of turning, each sent while the one before still has
# FEED_AHEAD_S to go, and Stop sends no more of them (#231). They are
# timed at FEED_SPEED, faster than the footage shows (62-69 pan stop to
# stop, #280; about 30 along a steep line): a guess too fast queues a
# little more, one too slow would leave the camera waiting between pieces.
FEED_LONGEST_S = 0.6
FEED_PIECE_S = 0.3
FEED_AHEAD_S = 0.2
FEED_SPEED = (75.0, 31.0)
# A painted frame younger than this means the picture is live.
FRAME_FRESH_S = 1.0
# A step moved the camera when this percent of the picture changed. The
# clock in the picture, or a person, changes far less of it (#135).
PAN_SHARE = 30
# A picture shift counts when its match costs under this share of no
# shift at all, and is at least MIN_SHIFT_PX thumbnail pixels (#140).
MATCH_TRUST = 0.7
MIN_SHIFT_PX = 2
# A loose match still counts as a seek step when it costs under this share
# of no shift and agrees with the sweep (#192, #205).
SEEK_LOOSE = 0.9
# The tilt scale is learned on the way down from at least this many full
# steps, the first after a turn the other way left out (#206 review).
DOWN_SCALE_STEPS = 3
# After Go, small moves until the view matches the one stored: each at
# most half a full step, and each must bring the view closer.
FINE_TRIES = 3
FINE_STEP = (STEP_X // 2, STEP_Y // 2)
# Once a trusted correction has led here, this many thumbnail pixels or
# less is a match: near alignment the no-shift cost is low too, so the
# trust ratio says nothing more (#171).
MATCH_NEAR_PX = 3
# Two corrections this close, in steps, are the same one: the stored
# position is off, not the count.
KEEP_AGREE = 6
# A view matched to the whole thumbnail pixel can still be most of a step
# off: SUB_STEP of a step or more, measured to a fraction of a pixel, is
# corrected once, by at most SUB_MAX steps (#199).
SUB_STEP = 0.6
SUB_MAX = 3
# The view's own jitter, in steps, frame to frame on a still camera (the
# owner's footage: about 0.05): changes under this are no move at all.
SUB_SLACK = 0.25
# A matched Go from a place the picture never confirmed, that needed this
# many steps or fewer, sets the count to the stored position: the motor's
# own error, a step or two each move, does not add up (#199). From a
# confirmed place such a fix is the stored position's, and two of them
# within KEEP_AGREE_SMALL steps are kept (#200 review).
ANCHOR_STEPS = 3
KEEP_AGREE_SMALL = 1
# Picture changes the camera makes itself are not motion in the room
# (#172): after a restart it turns through its range, and a new image
# setting changes the whole picture.
RESTART_QUIET_S = 90.0
IMAGE_QUIET_S = 3.0
# Every move is written here, beside the settings, for tuning.
MOVE_LOG = "moves.log"
MOVE_LOG_BYTES = 512 * 1024


ZONE_HINT = (
    "Zones: drag on the picture to mark what motion ignores, "
    "drag over a mark to clear it, Delete clears all"
)


ZOOM_STEPS = (1.0, 1.5, 2.0, 3.0, 4.0)


def zoom_box(
    width: int, height: int, zoom: float, fx: float, fy: float
) -> tuple[int, int, int, int]:
    """Part of a width x height picture shown at this zoom.

    (fx, fy) is the wanted center as a fraction of the picture. The box
    is moved, not shrunk, to stay inside the picture.
    """
    crop_w = max(1, round(width / zoom))
    crop_h = max(1, round(height / zoom))
    left = round(fx * width - crop_w / 2)
    top = round(fy * height - crop_h / 2)
    left = min(max(0, left), width - crop_w)
    top = min(max(0, top), height - crop_h)
    return left, top, left + crop_w, top + crop_h


def pixel_doubling(upscale: float) -> bool:
    """True when nearest is safe: a whole factor of 2 or more.

    At a whole factor every camera pixel becomes the same square, so
    nearest looks like bilinear's sharper twin and costs less. At 2.25x
    it makes 2 and 3 px wide pixels, and on-picture text looks ragged.
    """
    whole = round(upscale)
    return whole >= 2 and abs(upscale - whole) < 0.01


def next_zoom(zoom: float, closer: bool) -> float:
    steps = ZOOM_STEPS
    if closer:
        return next((step for step in steps if step > zoom), steps[-1])
    return next((step for step in reversed(steps) if step < zoom), steps[0])


class Viewer:
    def __init__(self, root, session_factory=Session, config_file=None):
        self.root = root
        self.session_factory = session_factory
        self.config_file = config_file or config_path()
        self.session = None
        self._photo = None
        self._jpeg = None
        self._watch_thread = None
        self._watch_gen = 0
        self._watch_stop = threading.Event()
        self._camera = threading.Lock()
        # When the camera was last sent a request (#252).
        self._asked_at = time.monotonic()
        self._pace = Pace()
        self._motion = MotionMeter()
        self._motion_pct = 0
        self._motion_box: tuple[int, int, int, int] | None = None
        self._frame_size = (0, 0)
        self._ping_ms: int | None = None
        self._ping_known = False
        self._ping_gen = 0
        self._player = None
        self._latest = None
        self._paint_due = False
        self._frame_lock = threading.Lock()
        self._web_at = 0.0
        self._web_seq = 0
        self._web_raw: "Image.Image | None" = None
        self._web_jpeg = b""
        self._web_sent = -1
        self._picture = None
        self._drawn = (0, 0)
        self._zoom = 1.0
        self._focus = (0.5, 0.5)
        # A left-button drag of the zoomed picture (#150): where the
        # pointer was, and the view's center then.
        self._pan_from: tuple[int, int, float, float] | None = None
        # Where the last picture went on the stage: left, top, shown
        # width and height, and the part of the picture it shows.
        self._placed: tuple[int, int, int, int, tuple[int, int, int, int]] | None = None
        root.title("MIPC local")
        root.minsize(880, 640)
        stored = {"host": "", "username": ""}
        start_note = "Enter the camera LAN address"
        try:
            stored = load_config(self.config_file)
        except ValueError:
            start_note = (
                "Settings could not be read. The old file is kept as "
                "config.json.broken"
            )
        except OSError:
            pass
        self.host = tk.StringVar(value=stored["host"])
        self.username = tk.StringVar(value=stored["username"])
        self.password = tk.StringVar()
        self._signed_password = ""
        self.new_password = tk.StringVar()
        self.confirm_password = tk.StringVar()
        self.watch = tk.BooleanVar(value=True)
        self.night = tk.StringVar(value="pc" if night_by_pc(stored) else "auto")
        # Exposure priority (#145): sent only once the owner chose.
        self._frame_rate_chosen = frame_rate_first(stored)
        self.frame_rate = tk.BooleanVar(value=self._frame_rate_chosen is True)
        # Night vision decided on this PC (#145): the mode last sent, the
        # keeper that decides, and when brightness was last measured.
        self._night_keeper = NightKeeper(*(night_levels(stored) or ()))
        self._night_sent = "day"
        self._night_checked = 0.0
        # A send waits for the camera; frames meanwhile do not decide.
        self._night_busy = False
        # Set dark level measuring: the session it measures on.
        self._calibrating: object | None = None
        # The session the keeper's decisions were sent to.
        self._night_session: object | None = None
        self._night_quiet_until = 0.0
        self._switch_settle: SwitchSettle | None = None
        self.flip = tk.BooleanVar(value=False)
        self.flicker = tk.StringVar(value="50 Hz")
        levels = slider_values(stored) or default_sliders()
        self._pending_sliders = slider_values(stored)
        self.brightness = tk.IntVar(value=levels["brightness"])
        self.contrast = tk.IntVar(value=levels["contrast"])
        self.saturation = tk.IntVar(value=levels["color"])
        self.sharpness = tk.IntVar(value=levels["sharpness"])
        self.mic_level = tk.IntVar(value=levels["microphone"])
        self.mic_mute = tk.BooleanVar(value=False)
        self.speaker_level = tk.IntVar(value=levels["speaker"])
        self.record = tk.BooleanVar(value=False)
        self.motion_day = tk.IntVar(value=levels["day_sensitivity"])
        self.motion_night = tk.IntVar(value=levels["night_sensitivity"])
        self.motion_track = tk.BooleanVar(value=False)
        self.motion_face = tk.BooleanVar(value=False)
        self.alarm = tk.BooleanVar(value=False)
        self.patrol = tk.BooleanVar(value=False)
        # Positions are kept on this PC as steps from a corner (#133).
        self._aim = Aim()
        self._aim.far = pan_range(stored)
        self._spots = stored_spots(stored)
        # Where the camera pointed when the picture last confirmed it: a
        # matched Go, or the stops of Find corner or Calibrate (#173).
        self._verified_at: tuple[int, int] | None = None
        # The correction each position needed on its last Go, kept once
        # the next Go needs the same (#173 review).
        self._anchored: int | None = None
        self._pending_keep: dict[int, tuple[int, int]] = {}
        self.move_step = tk.StringVar(value=f"Step {move_step(stored)}")
        self._route: dict | None = None
        self._route_gen = 0
        self._frame_at = 0.0
        # The last decoded frame, for picture matching (#140).
        self._last_frame: tuple[bytes, int, int] | None = None
        self._view_scale = view_scale(stored)
        self._speed = motor_speed(stored)
        # Pan speeds read from long Go moves since the start (#220).
        self._pan_seen: list[float] = []
        self._route_note = ""
        self._route_busy: object | None = None
        # Windows kept in the middle of this one, wherever it moves.
        self._popups: list[tk.Misc] = []
        # Moves are judged on the whole picture: motion zones would hide
        # a pan, so they have their own meter without zones.
        self._route_meter = ShareMeter()
        self._route_pct = 0
        # The picture shown ahead of the camera's own after a press (#211).
        self._lead = Lead()
        self._lead_job: str | None = None
        # The room the camera showed at rest, where the view at rest lies
        # in it (thumbnail px), whether that view was kept since the last
        # move went out, and where the lead's first picture lies (#288).
        self._room = Room()
        self._room_at: tuple[float, float] | None = None
        self._room_still = False
        self._room_due = 0.0
        self._lead_room: tuple[float, float] | None = None
        # Where the last lead's picture showed the view lies, until a move
        # goes out; and whether the room holds night (grey) pictures.
        self._room_measured: tuple[float, float] | None = None
        self._room_mode: bool | None = None
        # Pictures drawn, so a strip is made again for each new one.
        self._draw_count = 0
        # The picture as drawn, the strips beside it, and what they were
        # drawn for.
        self._shown_frame: "Image.Image | None" = None
        self._fill_photos: dict[str, "ImageTk.PhotoImage"] = {}
        self._fill_key: object = None
        self._fill_at: tuple[float, float] | None = None
        # The newest picture, while the lead holds it back as turning (#237).
        self._held: "Image.Image | None" = None
        # A frame waiting to be shown one interval after the last (#245).
        self._even_job: str | None = None
        self._even_picture: "Image.Image | None" = None
        self._even_at: float | None = None
        # A move button's mouse press moved: its release must not again.
        self._pressed_move = False
        # The next step of a move button held down.
        self._hold_job: str | None = None
        # The button held down has stepped again: its release drops the
        # presses still waiting, so the camera stops soon (#257 review).
        self._held_down = False
        # The arrow key down, if any: a held key repeats its press with no
        # release between (#278).
        self._key_down: str | None = None
        # Shown pixels per thumbnail pixel, from the last frame drawn.
        self._lead_scale: tuple[float, float] | None = None
        self._patrol_job: str | None = None
        self._patrol_session = None
        self._patrol_next = 1
        self._patrol_gen = 0
        self._nudging = False
        # Which way each axis was last sent (+1, -1), 0 when not known:
        # turning back takes up the gears' play first (#203).
        self._last_way = [0, 0]
        self._slack = SLACK_STEPS
        # Hand presses since the picture last stood still, to log how far
        # they turned against how far they were asked to (#203).
        self._hands: dict | None = None
        self._hands_job: str | None = None
        # Arrow presses waiting for the camera to take them (#193).
        self._hand_more = (0, 0)
        self._hand_job: str | None = None
        self._free_at = 0.0
        # The same queue's end at FEED_SPEED, the soonest the camera may be
        # free: long moves are paced from it (#234).
        self._free_fast = 0.0
        self._hand_session = None
        self.copy_pc = tk.BooleanVar(value=copy_enabled(stored))
        self.browser_lan = tk.BooleanVar(value=browser_lan(stored))
        self.picture_only = tk.BooleanVar(value=picture_only(stored))
        # The live position under the arrows (#207), and the turn on its
        # way: (from, to, started, seconds).
        self.position_text = tk.StringVar(value=position_line(None, 1.0))
        # Hover tips; the move pad's are made with it (#207).
        self._tips: list[HoverTip] = []
        self._turn: tuple[tuple[int, int], tuple[int, int], float, float] | None = None
        self._turn_job: str | None = None
        self.brighten = tk.BooleanVar(value=brighten(stored))
        self._brightener = Brightener()
        self._source: "Image.Image | None" = None
        self.motion_alert = tk.BooleanVar(value=motion_alert(stored))
        self._alert = MotionAlert()
        # Motion seen while Watch runs, kept for Footage's orange (#172).
        self._motion_log = MotionLog(self._footage_path)
        # A hand move keeps turning after its call returns.
        self._turned_until = 0.0
        self._motion.ignore = motion_zones(stored)
        self.edit_zones = tk.BooleanVar(value=False)
        # True marks zones, False clears them, None: no drag under way.
        self._zone_paint: bool | None = None
        self._zone_last: tuple[int, int] | None = None
        self._last_motion = ""
        self._title = "MIPC local"
        self._fullscreen = False
        self.segment = tk.StringVar(
            value=f"{segment_choice(stored)} min"
        )
        saved_folder = footage_choice(stored)
        self.footage_dir = tk.StringVar(
            value=saved_folder if saved_folder else str(FOOTAGE)
        )
        picked = picture_choice(stored) or "main"
        self.picture = tk.StringVar(value=_picture_label(picked))
        self.disk_label = tk.StringVar(value="No SD card")
        self._sd_buttons: list[ttk.Button] = []
        self._copy_gen = 0
        self._copy_stop = threading.Event()
        self._copy_thread = None
        self._copy_player = None
        self._decode = None
        self._copy_live = False
        self._stream_went_live = False
        self._stream_free_at = 0.0
        self._hold = False
        self._card = False
        self._connecting = False
        self._scale_job = None
        self._scale_pending: set[str] = set()
        self._hardware_sent = 0
        self._record_button = None
        self._window_job = None
        self._restored = window_size(stored)
        self.status = tk.StringVar(value=start_note)
        # Watch rewrites the status line every frame. Any other message
        # (a Store result, an error) keeps the line for NOTICE_S (#131).
        self._said_at = 0.0
        self._watch_said = ""
        self.status.trace_add("write", self._status_written)
        self._build()

    def _build(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        controls = ttk.Frame(self.root, padding=(12, 12, 12, 0))
        controls.grid(row=0, column=0, sticky="ew")
        controls.columnconfigure(0, weight=1, uniform="side")
        controls.columnconfigure(1, weight=3, uniform="side")
        camera = ttk.LabelFrame(controls, text="Camera", padding=8)
        camera.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        camera.columnconfigure(1, weight=1)
        camera.rowconfigure(3, weight=1)
        self._field(camera, 0, "IP address", self.host, False)
        self._field(camera, 1, "Username", self.username, False)
        password = self._field(camera, 2, "Password", self.password, True)
        password.bind("<Return>", self._enter_connect)
        button = ttk.Button(camera, text="Connect", command=self.connect)
        button.grid(row=3, column=1, sticky="sew", pady=(8, 0))
        self._tip(button, TIPS["Connect"])
        button = ttk.Button(camera, text="Settings", command=self._open_settings)
        button.grid(row=3, column=0, sticky="sew", pady=(8, 0), padx=(0, 8))
        self._tip(button, TIPS["Settings"])
        box = ttk.Checkbutton(
            camera,
            text="Browser page for other devices (plain HTTP)",
            variable=self.browser_lan,
            command=self._apply_browser_lan,
        )
        box.grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self._tip(box, TIPS["Browser page"])
        picture = ttk.LabelFrame(controls, text="Picture", padding=8)
        picture.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        for column in range(3):
            picture.columnconfigure(column, weight=1, uniform="act")
        button = ttk.Button(picture, text="Snapshot", command=self.snapshot)
        button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self._tip(button, TIPS["Snapshot"])
        button = ttk.Button(picture, text="Save", command=self.save)
        button.grid(row=0, column=1, sticky="ew", padx=4)
        self._tip(button, TIPS["Save"])
        box = ttk.Checkbutton(
            picture,
            text="Watch",
            variable=self.watch,
            command=self._toggle_watch,
        )
        box.grid(row=0, column=2, sticky="ew", padx=(4, 0))
        self._tip(box, TIPS["Watch"])
        button = ttk.Button(picture, text="Footage", command=self._open_footage)
        button.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        self._tip(button, TIPS["Footage"])
        size = ttk.Combobox(
            picture,
            textvariable=self.picture,
            values=("Main 1280x720", "Smaller"),
            state="readonly",
            width=16,
        )
        size.grid(row=2, column=1, sticky="ew", padx=4, pady=(8, 0))
        size.bind(
            "<<ComboboxSelected>>",
            lambda _event: self._apply_picture(),
        )
        ttk.Label(
            picture,
            text="Smaller is the second stream.",
        ).grid(row=2, column=2, sticky="w", pady=(8, 0))
        pad = ttk.Frame(picture)
        pad.grid(row=1, column=0, columnspan=2, pady=(8, 0))
        spots = ttk.Frame(picture)
        spots.grid(row=1, column=2, sticky="nw", pady=(8, 0))
        for slot in range(1, POSITION_SLOTS + 1):
            button = ttk.Button(
                spots,
                text=f"Go {slot}",
                width=5,
                command=lambda number=slot: self.go_position(number),
            )
            button.grid(row=(slot - 1) // 2, column=(slot - 1) % 2, padx=2, pady=2)
            self._tip(button, TIPS["Go"].format(slot=slot))
        self._store_button = ttk.Button(
            spots, text="Store", width=5, command=self._store_menu
        )
        self._store_button.grid(row=2, column=0, padx=2, pady=1)
        self._tip(self._store_button, TIPS["Store"])
        box = ttk.Checkbutton(
            spots,
            text="Patrol",
            variable=self.patrol,
            command=self._apply_patrol,
        )
        box.grid(row=2, column=1, padx=2, pady=1, sticky="w")
        self._tip(box, TIPS["Patrol"])
        for row, (text, command) in enumerate(
            (
                ("Find corner", self.find_corner),
                ("Calibrate", self.calibrate),
                ("Home", self.go_home),
                ("Restart", self.restart_camera),
            )
        ):
            # Two by two beside Store: a column of four would be taller
            # than the rows of Go and Store and take height from the picture.
            button = ttk.Button(spots, text=text, width=11, command=command)
            button.grid(
                row=row // 2,
                column=2 + row % 2,
                padx=(8 if row % 2 == 0 else 2, 2),
                pady=2,
                sticky="ew",
            )
            self._tip(button, TIPS[text])
        # The step, upright beside the arrows it sets, up for more: as tall
        # as the three rows of the pad, so it takes no height from the
        # picture (#213, #228).
        step = ttk.Frame(pad)
        step.grid(row=0, column=3, rowspan=3, padx=(8, 0), pady=2, sticky="ns")
        step.rowconfigure(1, weight=1)
        shown = ttk.Label(step, textvariable=self.move_step, width=7, anchor="center")
        shown.grid(row=0, column=0, sticky="ew")
        # The slider counts places in MOVE_STEPS, so a click in the trough
        # moves one place, 5 steps. The top is the largest step.
        self._step_slider = ttk.Scale(
            step,
            orient="vertical",
            from_=len(MOVE_STEPS) - 1,
            to=0,
            length=60,
            value=MOVE_STEPS.index(self._step_size()),
            takefocus=0,
            command=self._slide_step,
        )
        self._step_slider.grid(row=1, column=0, sticky="ns", pady=(2, 0))
        # Saved once, when the slider is let go. It never keeps the keys:
        # the arrows move the camera, not the slider.
        self._step_slider.bind("<ButtonRelease>", lambda _event: self._apply_step())
        self._step_slider.bind("<FocusIn>", lambda _event: self.stage.focus_set())
        self._tip(shown, TIPS["Step"])
        self._tip(self._step_slider, TIPS["Step"])
        self._tip(self._move(pad, 0, 1, "Up", 0, 1), TIPS["Up"])
        self._tip(self._move(pad, 1, 0, "Left", -1, 0), TIPS["Left"])
        self._tip(self._move(pad, 1, 2, "Right", 1, 0), TIPS["Right"])
        self._tip(self._move(pad, 2, 1, "Down", 0, -1), TIPS["Down"])
        for row, col, text, tip, x, y in DIAGONALS:
            self._tip(self._move(pad, row, col, text, x, y), tip)
        # Where the camera points, in the middle of the pad (#207).
        here = ttk.Label(pad, textvariable=self.position_text, anchor="center", justify="center")
        here.grid(row=1, column=1, padx=2, pady=2, sticky="ew")
        self._tip(here, TIPS["Position"])
        for column in range(3):
            pad.columnconfigure(column, minsize=88, uniform="move")
        self.stage = tk.Canvas(
            self.root,
            highlightthickness=0,
            background=self.root.cget("background"),
        )
        self.stage.grid(row=1, column=0, sticky="nsew", padx=12, pady=4)
        self.stage.bind("<Configure>", self._on_stage)
        bottom = ttk.Frame(self.root, padding=(12, 0, 12, 0))
        bottom.grid(row=2, column=0, sticky="ew")
        bottom.columnconfigure(0, weight=1, uniform="side")
        bottom.columnconfigure(1, weight=3, uniform="side")
        secret = ttk.LabelFrame(bottom, text="Change password", padding=8)
        secret.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        secret.columnconfigure(1, weight=1)
        self._field(secret, 0, "New password", self.new_password, True)
        self._field(secret, 1, "Confirm", self.confirm_password, True)
        button = ttk.Button(
            secret, text="Set password", command=self.change_password
        )
        button.grid(row=2, column=1, sticky="ew", pady=(8, 0))
        self._tip(button, TIPS["Set password"])
        self._hardware_form(bottom)
        line = ttk.Frame(self.root, padding=(12, 7))
        line.grid(row=3, column=0, sticky="ew")
        line.columnconfigure(0, weight=1)
        ttk.Label(line, textvariable=self.status).grid(
            row=0, column=0, sticky="ew"
        )
        for column, (text, variable, command) in enumerate(
            (
                ("Picture only", self.picture_only, self._apply_view),
                ("Motion alert", self.motion_alert, self._apply_alert),
                ("Edit zones", self.edit_zones, self._apply_zone_edit),
                ("Brighten", self.brighten, self._apply_brighten),
            ),
            start=1,
        ):
            box = ttk.Checkbutton(
                line, text=text, variable=variable, command=command
            )
            box.grid(row=0, column=column, sticky="e", padx=(0 if column == 1 else 10, 0))
            self._tip(box, TIPS[text])
        self._panels = (controls, bottom)
        self.stage.bind("<Double-Button-1>", self._toggle_view)
        self.stage.bind("<MouseWheel>", self._wheel)
        self.stage.bind("<Button-3>", self._zoom_reset)
        self.root.bind("<F11>", self._toggle_fullscreen)
        self.root.bind("<Map>", self._on_map, add="+")
        self.root.bind("<Escape>", self._leave_views)
        self._show_panels()
        size = self._restored
        if size is None:
            self.root.geometry(DEFAULT_WINDOW)
        else:
            self.root.geometry(f"{size[0]}x{size[1]}")
        self.root.bind("<Configure>", self._window_later)
        self.root.bind("<Configure>", self._recenter_popups, add="+")
        self.root.bind("<Destroy>", self._drop_window_timer, add="+")
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        for digit in "12346789":
            self.root.bind(f"<KeyPress-{digit}>", self._number_pad, add="+")
        # A held key repeats its press with no release between: any release,
        # the number pad's digits too, or the keys going elsewhere ends it.
        self.root.bind("<KeyRelease>", self._arrow_up, add="+")
        self.root.bind("<FocusOut>", self._arrow_lost, add="+")
        for key, move in ARROW_MOVES.items():
            self.root.bind(
                f"<KeyPress-{key}>",
                lambda event, pair=move: self._arrow(event, pair),
            )
        self.stage.bind("<Button-1>", self._zone_press)
        self.stage.bind("<B1-Motion>", self._zone_drag)
        self.stage.bind("<ButtonRelease-1>", self._zone_release)
        self.stage.bind("<FocusOut>", self._end_pan, add="+")
        self.root.bind("<Delete>", self._zones_clear)
        self._arm_destroy()

    def _arm_destroy(self) -> None:
        root = self.root
        close = root.destroy

        def destroy() -> None:
            self._destroyed = True
            self._cancel_window_timer()
            close()

        root.destroy = destroy  # type: ignore[method-assign]

    def _open_footage(self) -> None:
        from mipc_local.review import FootageWindow

        current = getattr(self, "_footage", None)
        if current is not None:
            try:
                alive = bool(current.window.winfo_exists())
            except tk.TclError:
                alive = False
            if alive:
                current.refresh()
                current.window.lift()
                return
        self._footage = FootageWindow(
            self.root,
            _SpanSource(self),
            folder=self._footage_path(),
            begin=self._begin_card,
            hold=self._hold_card,
            end=self._end_card,
            notice=self._open_notice,
        )
        self._keep_centered(self._footage.window)

    def _open_settings(self) -> None:
        if self.session is None:
            self.status.set("Connect first")
            return
        from mipc_local.settings import SettingsWindow

        current = getattr(self, "_settings", None)
        if current is not None:
            try:
                alive = bool(current.window.winfo_exists())
            except tk.TclError:
                alive = False
            if alive:
                current.window.lift()
                return
        # Kept before the first read, which keeps the window taking
        # input: a second click then finds this window.
        self._settings = SettingsWindow(self.root, self)
        self._keep_centered(self._settings.window)
        self._settings.refresh()

    def _field(
        self,
        form: tk.Widget,
        row: int,
        label: str,
        variable: tk.StringVar,
        secret: bool,
    ) -> ttk.Entry:
        ttk.Label(form, text=label, width=14, anchor="w").grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=2
        )
        entry = ttk.Entry(
            form, textvariable=variable, show="*" if secret else ""
        )
        entry.grid(row=row, column=1, sticky="ew", pady=2)
        return entry

    def _move(
        self,
        pad: tk.Widget,
        row: int,
        col: int,
        text: str,
        tilt_x: int,
        tilt_y: int,
    ) -> ttk.Button:
        button = ttk.Button(
            pad,
            text=text,
            width=10,
            # Space on the button moves through the command.
            command=lambda x=tilt_x, y=tilt_y: self._move_command(x, y),
        )
        # The mouse moves on press, not release: a click is held for a
        # tenth of a second or so before it lets go (#211). Added to Tk's
        # own press, which still takes focus and shows the button pressed,
        # and to the hover tip's, which hides the tip (#212 review).
        button.bind(
            "<ButtonPress>",
            lambda event, x=tilt_x, y=tilt_y: self._press_move(event, x, y),
            add="+",
        )
        button.bind("<ButtonRelease>", self._release_move, add="+")
        button.grid(row=row, column=col, padx=2, pady=2, sticky="ew")
        return button

    def _press_move(self, event: tk.Event, x: int, y: int) -> None:
        if event.num != 1 or event.widget.instate(["disabled"]):
            return
        self._pressed_move = True
        # After Tk's own press has drawn the button pressed: the send
        # runs the event loop, and a release handled before that press
        # would leave the button drawn pressed (#212 re-review).
        self.root.after_idle(lambda: self.step(x, y))
        # A press again soon after a release: one chain of steps, not two.
        self._hold_stop()
        self._held_down = False
        button = event.widget
        self._hold_job = self.root.after(
            HOLD_START_MS, lambda: self._hold_step(button, x, y)
        )

    def _hold_step(self, button: ttk.Button, x: int, y: int) -> None:
        """One more step while the button is held down."""
        self._hold_job = None
        # Tk draws a button pressed only while the mouse is down on it: a
        # release lost to another window, or the pointer moved off, stops.
        if not self._pressed_move or not button.instate(["pressed"]):
            return
        self._held_down = True
        piece = self._hold_piece(x, y)
        if piece is None:
            # Before the step: its send takes about 0.11 s, and the steps
            # due meanwhile wait to go out with the next (#193).
            self._hold_job = self.root.after(
                HOLD_EVERY_MS, lambda: self._hold_step(button, x, y)
            )
            self.step(x, y)
            return
        # Before the send, which runs the window's timers: a tick during it
        # finds the send out and waits for the next (#278).
        self._hold_job = self.root.after(
            HOLD_POLL_MS, lambda: self._hold_step(button, x, y)
        )
        if piece:
            self._hold_send(x, y, piece)

    def _hold_piece(self, x: int, y: int) -> int | None:
        """Steps along (x, y) that top the camera's queue up to
        HOLD_QUEUE_S of turning once it is under HOLD_REFILL_S: 0 while it
        has enough, or while a send is out. None without a speed: then a
        Step at a time (#278)."""
        speed = self._hold_speed()
        if speed is None:
            return None
        left = self._turn_left()
        if self._nudging or left >= HOLD_REFILL_S:
            return 0
        along = speed[1] if abs(y) * PAN_TILT_RATIO > abs(x) else speed[0]
        steps = math.ceil((HOLD_QUEUE_S - left) * along / math.hypot(x, y))
        # A tilt or a steep line turns 5 steps in about 0.17 s: never a
        # piece of a step or two, a send for little.
        return max(HOLD_PIECE_LEAST, steps)

    def _hold_send(self, x: int, y: int, piece: int) -> None:
        """Send a held button's or key's piece. The camera's frames are
        shown as they come while it is held: a kept picture slid on until
        its edge was 40 % of the window (#278). Only with a lead running:
        otherwise the mark would outlast this hold."""
        self._lead.steady = True
        self.nudge(x * piece, y * piece, speed=self._hold_speed())
        if not self._lead.leading():
            self._lead.steady = False

    def _hold_speed(self) -> tuple[float, float] | None:
        """The speed a held button's pieces turn at (#282)."""
        if self._speed is None:
            return None
        return (self._speed[0] * HOLD_SPEED_SHARE, self._speed[1] * HOLD_SPEED_SHARE)

    def _hold_stop(self) -> None:
        if self._hold_job is not None:
            self.root.after_cancel(self._hold_job)
            self._hold_job = None

    def _release_move(self, _event: tk.Event) -> None:
        if self._held_down:
            # Held down: the presses still waiting are the hold's, and at
            # a big Step they would turn the camera seconds past the
            # release. A click's own waiting presses go out (#257 review).
            self._held_down = False
            self._hand_drop()
        # Tk's own release runs the command after this, when the pointer
        # is still on the button; off it, it does not. Either way the
        # press is forgotten once Tk is done with the release.
        self.root.after_idle(self._forget_press)

    def _forget_press(self) -> None:
        self._pressed_move = False

    def _move_command(self, x: int, y: int) -> None:
        """The button's command: Space on it, or the end of a mouse press
        that moved already."""
        if self._pressed_move:
            self._pressed_move = False
            return
        self.step(x, y)

    def _hardware_form(self, bottom: ttk.Frame) -> None:
        form = ttk.LabelFrame(bottom, text="Hardware", padding=4)
        form.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        form.columnconfigure(0, weight=1, uniform="hw")
        form.columnconfigure(1, weight=1, uniform="hw")
        left = ttk.Frame(form)
        right = ttk.Frame(form)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        right.grid(row=0, column=1, sticky="nsew")
        left.columnconfigure(1, weight=1)
        right.columnconfigure(1, weight=1)
        night = ttk.Frame(left)
        night.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(night, text="Night vision").grid(row=0, column=0, sticky="w")
        ttk.Label(
            night,
            text="Auto is the camera's sensor. PC decides from the picture.",
            wraplength=220,
        ).grid(row=0, column=1, sticky="w", padx=(8, 0))
        choices = ttk.Frame(night)
        choices.grid(row=1, column=0, sticky="w")
        for column, (text, value) in enumerate(
            (("Auto", "auto"), ("PC", "pc"), ("Off", "day"), ("On", "night"))
        ):
            choice = ttk.Radiobutton(
                choices,
                text=text,
                value=value,
                variable=self.night,
                command=self._apply_night,
            )
            choice.grid(row=0, column=column, sticky="w", padx=(0, 6))
            self._tip(choice, TIPS[text])
        extra = ttk.Frame(night)
        extra.grid(row=1, column=1, sticky="w", padx=(8, 0))
        box = ttk.Checkbutton(
            extra,
            text="Frame rate first",
            variable=self.frame_rate,
            command=self._apply_frame_rate,
        )
        box.grid(row=0, column=0, sticky="w")
        self._tip(box, TIPS["Frame rate first"])
        button = ttk.Button(
            extra,
            text="Set dark level",
            command=self._calibrate_night,
        )
        button.grid(row=0, column=1, sticky="w", padx=(6, 0))
        self._tip(button, TIPS["Set dark level"])
        box = ttk.Checkbutton(
            left,
            text="Flip picture",
            variable=self.flip,
            command=self._apply_misc,
        )
        box.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        self._tip(box, TIPS["Flip picture"])
        power = ttk.Combobox(
            left,
            textvariable=self.flicker,
            values=("60 Hz", "50 Hz"),
            state="readonly",
            width=8,
        )
        power.grid(row=2, column=0, sticky="w", pady=(4, 0))
        power.bind("<<ComboboxSelected>>", lambda _event: self._apply_misc())
        ttk.Label(
            left,
            text="50 Hz in Europe. 60 Hz in North America.",
            wraplength=220,
        ).grid(row=2, column=1, sticky="w", padx=(8, 0))
        self._scale(left, 3, "Microphone", self.mic_level, "mic")
        box = ttk.Checkbutton(
            left,
            text="Mute",
            variable=self.mic_mute,
            command=self._apply_mic,
        )
        box.grid(row=4, column=0, columnspan=2, sticky="w")
        self._tip(box, TIPS["Mute"])
        self._scale(left, 5, "Speaker", self.speaker_level, "speaker")
        ttk.Label(left, textvariable=self.disk_label).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(4, 0)
        )
        self._record_button = ttk.Checkbutton(
            left,
            text="Record",
            variable=self.record,
            command=self._apply_record,
        )
        self._record_button.grid(
            row=7, column=0, columnspan=2, sticky="w"
        )
        self._tip(self._record_button, TIPS["Record"])
        self._record_button.state(["disabled"])
        actions = ttk.Frame(left)
        actions.grid(
            row=8, column=0, columnspan=2, sticky="ew", pady=(4, 0)
        )
        self._sd_buttons = []
        for column, (text, action) in enumerate(
            (
                ("Format", "format"),
                ("Repair", "repair"),
                ("Mount", "mount"),
                ("Unmount", "umount"),
            )
        ):
            button = ttk.Button(
                actions,
                text=text,
                command=lambda name=action: self._disk_action(name),
            )
            button.grid(row=0, column=column, sticky="ew", padx=(0, 4))
            button.state(["disabled"])
            self._tip(button, TIPS[text])
            self._sd_buttons.append(button)
        self._scale(right, 0, "Brightness", self.brightness, "image")
        self._scale(right, 1, "Contrast", self.contrast, "image")
        self._scale(right, 2, "Color", self.saturation, "image")
        self._scale(right, 3, "Sharpness", self.sharpness, "image")
        copy_row = ttk.Frame(right)
        copy_row.grid(
            row=4, column=0, columnspan=2, sticky="ew", pady=(4, 0)
        )
        box = ttk.Checkbutton(
            copy_row,
            text="Copy to this PC",
            variable=self.copy_pc,
            command=self._apply_copy,
        )
        box.grid(row=0, column=0, sticky="w")
        self._tip(box, TIPS["Copy to this PC"])
        button = ttk.Button(
            copy_row, text="Folder", command=self._choose_folder
        )
        button.grid(row=0, column=1, sticky="w", padx=(8, 0))
        self._tip(button, TIPS["Folder"])
        ttk.Label(copy_row, text="Increment").grid(
            row=0, column=2, sticky="w", padx=(8, 0)
        )
        length = ttk.Combobox(
            copy_row,
            textvariable=self.segment,
            values=("5 min", "15 min", "30 min", "45 min", "60 min"),
            state="readonly",
            width=8,
        )
        length.grid(row=0, column=3, sticky="w", padx=(8, 0))
        length.bind(
            "<<ComboboxSelected>>", lambda _event: self._apply_copy()
        )
        kept = ttk.Frame(right)
        kept.grid(row=5, column=0, columnspan=2, sticky="ew")
        ttk.Label(kept, textvariable=self.footage_dir).grid(
            row=0, column=0, sticky="w"
        )
        ttk.Label(
            kept,
            text=(
                "Keeps 30 days. Increment splits this copy. "
                "The card stays continuous."
            ),
            wraplength=420,
        ).grid(row=0, column=1, sticky="w", padx=(8, 0))
        self._scale(
            right, 6, "Day sensitivity", self.motion_day, "motion",
            tip=TIPS["Day sensitivity"],
        )
        self._scale(
            right, 7, "Night sensitivity", self.motion_night, "motion",
            tip=TIPS["Night sensitivity"],
        )
        flags = ttk.Frame(right)
        flags.grid(row=8, column=0, columnspan=2, sticky="w", pady=(4, 0))
        box = ttk.Checkbutton(
            flags,
            text="Track",
            variable=self.motion_track,
            command=self._apply_motion,
        )
        box.grid(row=0, column=0, sticky="w", padx=(0, 8))
        self._tip(box, TIPS["Track"])
        box = ttk.Checkbutton(
            flags,
            text="Face",
            variable=self.motion_face,
            command=self._apply_motion,
        )
        box.grid(row=0, column=1, sticky="w", padx=(0, 8))
        self._tip(box, TIPS["Face"])
        box = ttk.Checkbutton(
            flags,
            text="Alarm",
            variable=self.alarm,
            command=self._apply_alarm,
        )
        box.grid(row=0, column=2, sticky="w")
        self._tip(box, TIPS["Alarm"])
        defaults = ttk.Button(
            flags, text="Defaults", command=self._apply_defaults
        )
        defaults.grid(row=0, column=3, sticky="w", padx=(8, 0))
        self._tip(defaults, _defaults_tip())

    def _tip(self, widget: tk.Misc, text: str) -> None:
        self._tips.append(HoverTip(widget, text))

    def _scale(
        self,
        form: ttk.Frame,
        row: int,
        label: str,
        variable: tk.IntVar,
        kind: str,
        tip: str = "",
    ) -> None:
        name = ttk.Label(form, text=label, anchor="w")
        name.grid(row=row, column=0, sticky="w", pady=1)
        slider = ttk.Scale(
            form,
            from_=0,
            to=100,
            variable=variable,
            command=lambda _value, name=kind: self._scale_later(name),
        )
        slider.grid(row=row, column=1, sticky="ew", padx=(6, 0), pady=1)
        if tip:
            self._tip(name, tip)
            self._tip(slider, tip)
        percent = tk.StringVar(value=f"{int(variable.get())}%")

        def refresh(*_args: object) -> None:
            percent.set(f"{int(variable.get())}%")

        variable.trace_add("write", refresh)
        ttk.Label(form, textvariable=percent, width=5, anchor="e").grid(
            row=row, column=2, sticky="e", padx=(6, 0)
        )

    def _scale_later(self, kind: str) -> None:
        if self._hold:
            return
        self._scale_pending.add(kind)
        if self._scale_job is not None:
            self.root.after_cancel(self._scale_job)
        self._scale_job = self.root.after(400, self._apply_scales)

    def _apply_scales(self) -> None:
        self._scale_job = None
        pending = set(self._scale_pending)
        self._scale_pending.clear()
        saved = self._save_sliders()
        if self.session is None:
            if pending and saved:
                self.status.set("Saved on this PC; sent to the camera on Connect")
            return
        def send() -> None:
            steps = (
                ("image", lambda: self._apply_image("Picture saved")),
                ("mic", self._apply_mic),
                ("speaker", self._apply_speaker),
                ("motion", self._apply_motion),
            )
            failures: list[str] = []
            for name, step in steps:
                if name in pending and step() is False:
                    failures.append(self.status.get())
            # A later success must not hide an earlier failure (#143).
            if failures:
                self.status.set("; ".join(failures))

        self._keep_save_failure(saved, send)

    def _image_setup(self) -> ImageSetup:
        if self._calibrating is not None:
            mode = "day"
        elif self.night.get() == "pc":
            mode = self._night_sent
        else:
            mode = self.night.get()
        return ImageSetup(
            mode=night_mode(mode),
            brightness=level(self.brightness.get()),
            contrast=level(self.contrast.get()),
            saturation=level(self.saturation.get()),
            sharpness=level(self.sharpness.get()),
            frame_rate=self._frame_rate_chosen,
        )

    def _apply_frame_rate(self) -> None:
        if self._hold:
            return
        wanted = bool(self.frame_rate.get())
        previous = self._frame_rate_chosen
        word = "on" if wanted else "off"
        if self.session is None:
            # The choice is kept only once a camera took it: a camera
            # that refuses it would then refuse every picture change.
            self._show_frame_rate(previous)
            self.status.set("Connect first: the camera has to take Frame rate first")
            return
        self._frame_rate_chosen = wanted
        setup = self._image_setup()
        session = self.session

        def send_and_read() -> object:
            session.set_image(setup)
            return session.read_image().frame_rate

        def said(kept: object) -> str:
            self._log_move(f"frame rate first {word}: camera reports {kept}")
            if kept is None:
                return (
                    f"Frame rate first {word} sent. The camera does not report "
                    "it: compare the fps in the status line"
                )
            if kept == wanted:
                return f"Frame rate first {word}: the camera kept it"
            return f"Frame rate first {word}: the camera did not keep it"

        if not self._run_hardware(send_and_read, said):
            # Refused: back to what was sent before, and nothing saved.
            self._frame_rate_chosen = previous
            self._show_frame_rate(previous)
            return
        self._save_setting(frame_rate=wanted)

    def _show_frame_rate(self, chosen: bool | None) -> None:
        held = self._hold
        self._hold = True
        try:
            self.frame_rate.set(chosen is True)
        finally:
            self._hold = held

    def _calibrate_night(self) -> None:
        """Set dark level (#145): measure this room in colour now and
        make it the light at which PC turns night vision on."""
        if self.session is None:
            self.status.set("Connect first")
            return
        if self._route is not None or self._night_busy or self._calibrating is not None:
            self.status.set("Wait until the camera is still, then Set dark level")
            return
        if not self.watch.get() or time.monotonic() - self._frame_at > 3:
            self.status.set("Turn on Watch first: the level is measured from the picture")
            return
        session = self.session
        # While measuring, every picture send carries colour and the PC
        # keeper decides nothing (#159 review).
        self._calibrating = session
        sent = self._run_hardware(
            lambda setup=self._image_setup(): session.set_image(setup),
            "Measuring the dark level: night vision off for a few seconds",
        )
        if not sent:
            self._calibrating = None
            return
        self._switch_quiet(time.monotonic())
        self._log_move("dark level: measuring in colour")
        state = {"samples": [], "seen": time.monotonic(), "misses": 0}
        wait_ms = int((PROBE_LOOK_S + 1) * 1000)
        self.root.after(wait_ms, lambda: self._dark_sample(session, state))

    def _dark_sample(self, session: object, state: dict) -> None:
        if self._calibrating is not session:
            return
        if self.session is not session:
            self._end_calibration("Dark level not set: the camera was disconnected")
            return
        samples: list[float] = state["samples"]
        frame = self._last_frame
        fresh = self.watch.get() and frame is not None and self._frame_at > state["seen"]
        value = picture_brightness(*frame) if fresh and frame is not None else None
        if value is None:
            # Only a frame that came after the last one, and after the
            # switch to colour, is the room as it is now.
            state["misses"] += 1
            if state["misses"] > DARK_MISSES:
                self._end_calibration("Dark level not set: no picture from the camera")
                return
            self.root.after(1000, lambda: self._dark_sample(session, state))
            return
        state["seen"] = self._frame_at
        samples.append(value)
        if len(samples) < DARK_SAMPLES:
            self.root.after(1000, lambda: self._dark_sample(session, state))
            return
        room = sum(samples) / len(samples)
        if room > DARK_MAX:
            self._end_calibration(
                f"Dark level not set: the room is light (brightness {room:.0f}). "
                "Press it when the room is as dark as it gets before night vision"
            )
            return
        on, off = levels_from_dark(room)
        self._log_move(f"dark level: room {room:.0f}, on under {on}, off from {off}")
        if not self._save_setting(levels=(on, off)):
            self._end_calibration(self.status.get())
            return
        self._night_keeper.on = on
        self._night_keeper.off = off
        hint = "" if self.night.get() == "pc" else " Choose PC to use it."
        self._end_calibration(
            f"Dark level set: night vision goes on under brightness {on} "
            f"(this room now {room:.0f}), off from {off}.{hint}"
        )

    def _end_calibration(self, text: str) -> None:
        """Stop measuring and give the camera the owner's mode back."""
        self._calibrating = None
        if self.session is None:
            self.status.set(text)
            return
        if self.night.get() == "pc":
            # The keeper starts over from the next frame: colour, a look.
            self._night_keeper.lost()
            self.status.set(text)
            return
        if self._apply_image(text):
            self._switch_quiet(time.monotonic())
            return
        failure = self.status.get()
        self.status.set(f"{text} Night vision mode not sent: {failure}")

    def _apply_image(self, status: str) -> bool:
        setup = self._image_setup()
        # A new brightness or contrast changes the whole picture: quiet
        # from the send, and again from its answer.
        self._quiet_for(IMAGE_QUIET_S)
        try:
            return self._run_hardware(lambda: self.session.set_image(setup), status)
        finally:
            self._quiet_for(IMAGE_QUIET_S)

    def _apply_night(self) -> None:
        if self._hold:
            return
        by_pc = self.night.get() == "pc"
        self._save_night_choice(by_pc)
        if by_pc:
            self._log_move("night PC on: checking the light")
            if self.session is None:
                self._night_keeper.lost()
                self.status.set("Night vision decided by this PC after Connect")
                return
            # Start in colour: the first decision is a measurement.
            self._night_sent = self._night_keeper.start(
                time.monotonic(), self._frame_brightness()
            )
            self._night_session = self.session
            self._night_send("Night vision decided by this PC: checking the light")
            return
        names = {
            "auto": "Night vision auto",
            "day": "Night vision off",
            "night": "Night vision on",
        }
        if self._apply_image(names.get(self.night.get(), "Night vision auto")):
            # A switch by hand changes the whole picture too (#195).
            self._switch_quiet(time.monotonic())

    def _switch_quiet(self, now: float) -> None:
        """Motion is not judged until the picture took the switch and
        settled, NIGHT_QUIET_S at most (#195)."""
        self._night_quiet_until = now + NIGHT_QUIET_S
        self._switch_settle = SwitchSettle(now, self._frame_brightness())
        # A new picture altogether: Brighten starts from its own levels.
        self._brightener.reset()

    def _frame_brightness(self) -> float | None:
        """The live picture's brightness now, or None without one."""
        frame = self._last_frame
        if frame is None or time.monotonic() - self._frame_at > FRAME_FRESH_S:
            return None
        return picture_brightness(*frame)

    def _switch_tick(self, data: bytes, width: int, height: int, now: float) -> None:
        settle = self._switch_settle
        if settle is None:
            return
        if now >= self._night_quiet_until:
            self._switch_settle = None
            return
        if settle.samples and now - settle.samples[-1][0] < SWITCH_SAMPLE_S:
            return
        brightness = picture_brightness(data, width, height)
        if brightness is not None and settle.feed(now, brightness):
            self._night_quiet_until = now
            self._switch_settle = None
            # The meter still holds the switch's own change for a second:
            # start it afresh, or that change raises the alert (#196 review).
            self._motion.reset()

    def _save_night_choice(self, by_pc: bool) -> None:
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                night_pc=by_pc,
            )
        except (OSError, ValueError) as exc:
            self.status.set(f"Settings file not saved: {_status_text(exc)}")

    def _night_tick(self, data: bytes, width: int, height: int) -> None:
        """Measure brightness every 2 s and let the keeper decide."""
        if self.night.get() != "pc" or self.session is None or self._hold:
            return
        # A switch during a move reads as movement and spoils the picture
        # match (#148 review); a send still waiting decides nothing.
        if self._route is not None or self._night_busy or self._calibrating is not None:
            return
        now = time.monotonic()
        # During a look in colour every quarter second, so the look ends
        # as soon as the picture has settled (#195).
        every = LOOK_CHECK_S if self._night_keeper.look_since is not None else NIGHT_CHECK_S
        if now - self._night_checked < every:
            return
        self._night_checked = now
        if self.session is not self._night_session:
            # A new Connect: the camera may be in its own mode again.
            self._night_session = self.session
            self._night_keeper.lost()
        if self._night_keeper.mode is None:
            self._night_sent = self._night_keeper.start(
                now, picture_brightness(data, width, height)
            )
            self._log_move("night PC: checking the light")
            self._night_later("Night vision decided by this PC: checking the light")
            return
        brightness = picture_brightness(data, width, height)
        if brightness is None:
            return
        decided = self._night_keeper.update(now, brightness)
        if decided is None:
            return
        self._night_sent = decided
        reason = self._night_keeper.reason
        self._log_move(f"night {decided} brightness={brightness:.0f} ({reason})")
        word = "on" if decided == "night" else "off"
        self._night_later(f"Night vision {word} (PC: {reason})")

    def _night_later(self, status: str) -> None:
        """Send from the event loop, not from inside a frame: the send
        lets the window draw while it waits, which would draw frames
        inside this one (#148 review)."""
        self._night_busy = True
        self.root.after(0, lambda: self._night_send(status))

    def _night_send(self, status: str) -> None:
        self._night_busy = True
        try:
            setup = self._image_setup()
            sent = self.session is not None and self._run_hardware(
                lambda: self.session.set_image(setup), status, reread=False
            )
            if not sent:
                # Try again later rather than trust a mode the camera
                # never took; not on every check, which would send and
                # log every 2 s while the camera refuses.
                self._night_keeper.lost()
                self._night_checked = (
                    time.monotonic() + NIGHT_RETRY_S - NIGHT_CHECK_S
                )
                return
            now = time.monotonic()
            self._night_keeper.sent(now)
            self._switch_quiet(now)
        finally:
            self._night_busy = False

    def _apply_misc(self) -> None:
        if self._hold:
            return
        setup = MiscSetup(
            flip=1 if self.flip.get() else 0,
            power_freq=flicker_value(self.flicker.get()),
        )
        self._run_hardware(
            lambda: self.session.set_misc(setup), "Picture saved"
        )

    def _apply_mic(self) -> bool | None:
        if self._hold:
            return
        level_now = self.mic_level.get()
        silent = self.mic_mute.get()
        return self._run_hardware(
            lambda: self.session.set_mic(level_now, silent),
            "Microphone saved",
        )

    def _apply_speaker(self) -> bool | None:
        if self._hold:
            return
        heard = self.speaker_level.get()
        setup = SpeakerSetup(level=level(heard))
        return self._run_hardware(
            lambda: self.session.set_speaker(setup), "Speaker saved"
        )

    def _apply_record(self) -> None:
        if self._hold:
            return
        enabled = bool(self.record.get())
        text = "Recording on" if enabled else "Recording off"
        self._run_hardware(lambda: self.session.set_record(enabled), text)

    def _apply_motion(self) -> bool | None:
        if self._hold:
            return
        day = self.motion_day.get()
        night = self.motion_night.get()
        track = bool(self.motion_track.get())
        face = bool(self.motion_face.get())
        return self._run_hardware(
            lambda: self.session.set_motion(day, night, track, face),
            "Motion saved",
        )

    def _apply_alarm(self) -> None:
        if self._hold:
            return
        enabled = bool(self.alarm.get())
        text = "Alarm on" if enabled else "Alarm off"
        self._run_hardware(lambda: self.session.set_alarm(enabled), text)

    def _run_hardware(
        self,
        action: Callable[[], object],
        status: str | Callable[[object], str],
        reread: bool = True,
    ) -> bool:
        """Send one change. ``status`` is the text, or makes it from the
        action's result. Return whether the camera took the change.

        When the camera refuses, the controls are read back from it, so
        the window does not keep showing a value the camera never took
        (#143 item 5). ``reread`` False is for sends that retry on
        their own."""
        if self.session is None:
            self.status.set("Connect first")
            return False
        session = self.session
        # A change sent while a hardware read waits makes that read old.
        self._hardware_sent += 1

        def same_session() -> None:
            # A Connect can finish while this waits for the lock; the
            # change belongs to the camera it was made for.
            if self.session is not session:
                raise RuntimeError("Reconnected. The change was not sent")
            return action()

        try:
            result = self._camera_call(same_session)
        except Exception as exc:
            self.status.set(_status_text(exc))
            # A transport failure (no answer, or an HTTP error status) is
            # not read back: the read would most likely fail the same
            # way, after another wait (#155 review).
            if reread and _transport_text(exc) is None:
                self.root.after(0, self._reread_hardware)
            return False
        self.status.set(status(result) if callable(status) else status)
        return True

    def _reread_hardware(self) -> None:
        """Show the camera's settings as they are, keeping the message.

        Nothing changes when the read fails, or when a control was used
        meanwhile: its own send is on the way."""
        read = getattr(self.session, "read_hardware", None)
        if read is None or self._scale_job is not None or self._scale_pending:
            return
        sent = self._hardware_sent
        try:
            state = self._camera_call(read)
        except Exception:
            return
        if sent != self._hardware_sent or self._scale_job is not None:
            return
        self._show_hardware(state)

    def _can_pump(self) -> bool:
        """Whether to serve the window's events while waiting.

        Minimized too: a minimized window is not viewable, but worker
        threads still wait on it for every Tk call they make, so Watch
        and the browser page stalled for a whole camera request (audit,
        #183). Only a withdrawn window, as in the tests, is left alone.
        """
        return self.root.state() != "withdrawn"

    def _camera_call(self, fn: Callable[[], _T]) -> _T:
        """Run one camera request without stopping the window.

        A request can take up to the session timeout, and a Watch or Copy
        thread may hold the camera lock for one of its own. The request
        runs on a worker and the window keeps drawing and taking input.
        The worker never touches Tk: read every variable before calling.
        """
        self._asked_at = time.monotonic()
        if threading.current_thread() is not threading.main_thread():
            with self._camera:
                return fn()
        box: dict[str, object] = {}

        def work() -> None:
            try:
                with self._camera:
                    box["value"] = fn()
            except BaseException as exc:
                box["error"] = exc

        thread = threading.Thread(target=work, name="mipc-camera", daemon=True)
        thread.start()
        pump = True
        while thread.is_alive():
            if pump:
                try:
                    if self._can_pump():
                        self.root.update()
                except tk.TclError:
                    pump = False
            thread.join(CALL_DRAW_S)
        if getattr(self, "_destroyed", False):
            # The window closed while the request ran. Callers draw the
            # answer next, and a destroyed window raises TclError.
            raise RuntimeError("The window closed")
        error = box.get("error")
        if isinstance(error, BaseException):
            raise error
        return box.get("value")  # type: ignore[return-value]

    def _slider_map(self) -> dict[str, tk.IntVar]:
        return {
            "brightness": self.brightness,
            "contrast": self.contrast,
            "color": self.saturation,
            "sharpness": self.sharpness,
            "microphone": self.mic_level,
            "speaker": self.speaker_level,
            "day_sensitivity": self.motion_day,
            "night_sensitivity": self.motion_night,
        }

    def _slider_payload(self) -> dict[str, int]:
        return {
            key: int(var.get()) for key, var in self._slider_map().items()
        }

    def _save_setting(self, **values: object) -> bool:
        """Save one change to the settings file; say so when it fails."""
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                **values,
            )
        except (OSError, ValueError) as exc:
            self.status.set(f"Settings file not saved: {_status_text(exc)}")
            return False
        return True

    def _save_sliders(self) -> bool:
        # The levels chosen are what the next Connect sends, whether or
        # not the settings file took them.
        self._pending_sliders = self._slider_payload()
        return self._save_setting(sliders=self._pending_sliders)

    def _keep_save_failure(self, saved: bool, send: Callable[[], object]) -> None:
        """Send a change; a failed settings save stays in the message."""
        failure = "" if saved else self.status.get()
        send()
        now = self.status.get()
        if failure and now != failure:
            self.status.set(f"{now}; {failure[0].lower()}{failure[1:]}")

    def _sliders_match(self, state: object, chosen: dict[str, int]) -> bool:
        image = getattr(state, "image")
        mic = getattr(state, "mic")
        speaker = getattr(state, "speaker")
        motion = getattr(state, "motion")
        return (
            chosen["brightness"] == image.brightness
            and chosen["contrast"] == image.contrast
            and chosen["color"] == image.saturation
            and chosen["sharpness"] == image.sharpness
            and chosen["microphone"] == mic.level
            and chosen["speaker"] == speaker.level
            and chosen["day_sensitivity"] == motion.day
            and chosen["night_sensitivity"] == motion.night
        )

    def _push_sliders(self) -> str:
        if self.session is None:
            return ""
        image = self._image_setup()
        mic_now = self.mic_level.get()
        mute = bool(self.mic_mute.get())
        speaker = SpeakerSetup(level=level(self.speaker_level.get()))
        day = self.motion_day.get()
        night = self.motion_night.get()
        track = bool(self.motion_track.get())
        face = bool(self.motion_face.get())

        def send_image() -> None:
            self.session.set_image(image)

        def send_mic() -> None:
            self.session.set_mic(mic_now, mute)

        def send_speaker() -> None:
            self.session.set_speaker(speaker)

        def send_motion() -> None:
            self.session.set_motion(day, night, track, face)

        for action in (send_image, send_mic, send_speaker, send_motion):
            try:
                self._camera_call(action)
            except Exception as exc:
                return _status_text(exc)
        return ""

    def _restore_sliders(self, state: object) -> str:
        chosen = (
            self._pending_sliders
            if self._pending_sliders is not None
            else default_sliders()
        )
        self._hold = True
        try:
            for key, value in chosen.items():
                self._slider_map()[key].set(value)
        finally:
            self._hold = False
            self._scale_pending.clear()
            if self._scale_job is not None:
                self.root.after_cancel(self._scale_job)
                self._scale_job = None
        if self._pending_sliders is None:
            self._save_sliders()
        reported = getattr(getattr(state, "image", None), "frame_rate", None)
        exposure_differs = (
            self._frame_rate_chosen is not None and reported != self._frame_rate_chosen
        )
        if self._sliders_match(state, chosen) and not exposure_differs:
            return ""
        return self._push_sliders()

    def _apply_defaults(self) -> None:
        self._hold = True
        try:
            for key, value in default_sliders().items():
                self._slider_map()[key].set(value)
        finally:
            self._hold = False
            self._scale_pending.clear()
            if self._scale_job is not None:
                self.root.after_cancel(self._scale_job)
                self._scale_job = None
        saved = self._save_sliders()
        if self.session is None:
            if saved:
                self.status.set("Defaults saved; sent to the camera on Connect")
            return
        def send() -> None:
            note = self._push_sliders()
            self.status.set(note or "Defaults saved")

        self._keep_save_failure(saved, send)

    def _footage_path(self) -> Path:
        text = self.footage_dir.get().strip()
        if "://" in text:
            return FOOTAGE
        path = Path(text)
        if not path.is_absolute():
            return FOOTAGE
        return path

    def _choose_folder(self) -> None:
        current = self._footage_path()
        initial = current if current.is_dir() else current.parent
        chosen = filedialog.askdirectory(
            parent=self.root, initialdir=str(initial)
        )
        if not chosen:
            self.status.set("Folder not changed")
            return
        if "://" in chosen or not Path(chosen).is_absolute():
            self.status.set("Choose a folder on this PC")
            return
        self.footage_dir.set(str(Path(chosen)))
        saved = self._save_folder()
        self._retarget_footage()
        if saved:
            self.status.set("Folder saved. The next copy uses it.")

    def _save_folder(self) -> bool:
        return self._save_setting(footage_dir=self.footage_dir.get())

    def _retarget_footage(self) -> None:
        current = getattr(self, "_footage", None)
        if current is None:
            return
        try:
            if current.window.winfo_exists():
                current.folder = self._footage_path()
                current.refresh()
        except tk.TclError:
            return

    def _apply_picture(self) -> None:
        notice = self._open_notice("Picture", "Loading...")
        opened = time.monotonic()
        try:
            if not self._save_setting(picture_size=_picture_name(self.picture.get())):
                # The size did not change: the stream stays as it was.
                return
            playing = (
                self._player is not None
                or self._decode is not None
                or self._copy_player is not None
            )
            self._stop_watch()
            self._stop_copy()
            if playing:
                notice.set_text("Loading...")
                self._pump(self._stream_free_at)
            self._pump(opened + 0.35)
            if (
                self.watch.get()
                and self.session is not None
                and hasattr(self.session, "stream_url")
                and not self._card
            ):
                self._start_watch()
            else:
                self._sync_copy()
            self.status.set("Picture size saved.")
        finally:
            notice.close()

    def _open_notice(
        self,
        title: str,
        text: str,
        on_stop: Callable[[], None] | None = None,
    ) -> object:
        try:
            visible = bool(self.root.winfo_viewable())
        except tk.TclError:
            visible = False
        if not visible:
            return _QuietNotice(title, text)
        # A notice takes the mouse: a button held down must not go on
        # stepping on a release it no longer sees (#257 review).
        self._hold_stop()
        notice = BusyNotice(self.root, title, text, on_stop)
        self._popups.append(notice.window)
        route_busy = self._route_busy
        if isinstance(route_busy, BusyNotice) and on_stop is None:
            # A notice during a move: when it closes, the move's window
            # blocks the viewer again.
            close = notice.close

            def close_and_regrab() -> None:
                close()
                if self._route_busy is route_busy:
                    route_busy.regrab()

            notice.close = close_and_regrab
        return notice

    def _on_map(self, event: tk.Event) -> None:
        """Shown again: a move started while minimized gets its window,
        with Stop, and the main window is blocked as for any move."""
        busy = self._route_busy
        if event.widget is not self.root or self._route is None:
            return
        if isinstance(busy, _QuietNotice):
            self._route_busy = self._open_notice(busy.title, busy.text, self.stop_route)

    def _keep_centered(self, window: tk.Misc) -> None:
        center_window(window, self.root)
        self._popups.append(window)

    def _recenter_popups(self, event: tk.Event) -> None:
        if event.widget is not self.root:
            return
        alive = []
        for window in self._popups:
            try:
                if window.winfo_exists():
                    alive.append(window)
            except tk.TclError:
                continue
        self._popups = alive
        for window in alive:
            center_window(window, self.root)

    def _pump(self, until: float) -> None:
        while time.monotonic() < until:
            try:
                if not self._can_pump():
                    return
                self.root.update()
            except tk.TclError:
                return
            time.sleep(0.05)

    def _begin_card(self) -> float:
        self._card = True
        self._stop_watch()
        self._stop_copy()
        remain = self._stream_free_at - time.monotonic()
        if remain < 0:
            return 0.0
        return min(remain, float(CARD_HOLD_S))

    def _hold_card(self) -> None:
        self._hold_stream()

    def _end_card(self) -> None:
        self._card = False
        if (
            self.watch.get()
            and self.session is not None
            and hasattr(self.session, "stream_url")
        ):
            self._start_watch()
            return
        self._sync_copy()

    def _disk_action(self, action: str) -> None:
        if self.session is None or not hasattr(self.session, "set_disk"):
            self.status.set("Connect first")
            return
        prompts = {
            "format": (
                "Format erases the SD card. This cannot be undone. "
                "The camera may restart. Continue?"
            ),
            "repair": (
                "Repair checks the card and keeps the video. "
                "The camera may restart. Continue?"
            ),
            "umount": (
                "Unmount stops the card. Recording to the card "
                "stops until Mount. Continue?"
            ),
        }
        if action in prompts:
            allowed = messagebox.askokcancel(
                "SD card", prompts[action], parent=self.root
            )
            if not allowed:
                self.status.set(f"{action.capitalize()} cancelled")
                return
        enabled = bool(self.record.get())
        names = {
            "format": "Format sent",
            "repair": "Repair sent",
            "mount": "Mount sent",
            "umount": "Unmount sent",
        }
        if self._run_hardware(
            lambda: self.session.set_disk(action, enabled),
            names.get(action, "SD card command sent"),
        ):
            # The card's label and Record change as the camera works:
            # read them again soon, and once more after a format or a
            # repair has had time (#143 item 7).
            self.root.after(DISK_REREAD_MS[0], self._reread_hardware)
            if action in ("format", "repair"):
                self.root.after(DISK_REREAD_MS[1], self._reread_hardware)

    def _load_hardware(self) -> str:
        read = getattr(self.session, "read_hardware", None)
        if read is None:
            return ""
        # A control used during the read is sent after it, because the
        # read holds the camera. Read again so the window shows the
        # camera as it is now, not as it was before that change.
        for _attempt in range(3):
            sent = self._hardware_sent
            try:
                state = self._camera_call(read)
            except Exception as exc:
                return _status_text(exc)
            if sent == self._hardware_sent:
                break
        self._show_hardware(state)
        note = self._restore_sliders(state)
        if state.disk.present and state.disk.enabled:
            session = self.session
            try:
                self._camera_call(lambda: session.set_record(True))
            except Exception as exc:
                return note or _status_text(exc)
        return note

    def _show_hardware(self, state) -> None:
        self._hold = True
        try:
            # The camera's mode is the owner's choice, except under PC and
            # while Set dark level holds it in colour (#159 review).
            if self.night.get() != "pc" and self._calibrating is None:
                self.night.set(state.image.mode)
            self.brightness.set(state.image.brightness)
            self.contrast.set(state.image.contrast)
            self.saturation.set(state.image.saturation)
            self.sharpness.set(state.image.sharpness)
            self.flip.set(bool(state.misc.flip))
            self.flicker.set(flicker_label(state.misc.power_freq))
            self.mic_level.set(state.mic.level)
            self.mic_mute.set(bool(state.mic.silent))
            self.speaker_level.set(state.speaker.level)
            self.disk_label.set(disk_text(state.disk))
            self.record.set(bool(state.disk.enabled))
            self.motion_day.set(state.motion.day)
            self.motion_night.set(state.motion.night)
            self.motion_track.set(bool(state.motion.track))
            self.motion_face.set(bool(state.motion.face))
            self.alarm.set(bool(state.alarm.enabled))
            card = ["!disabled"] if state.disk.present else ["disabled"]
            if self._record_button is not None:
                self._record_button.state(card)
            for button in self._sd_buttons:
                button.state(card)
        finally:
            self._hold = False
            self._scale_pending.clear()
            if self._scale_job is not None:
                self.root.after_cancel(self._scale_job)
                self._scale_job = None

    def connect(self) -> None:
        if self._connecting:
            self.status.set("Connect is already running")
            return
        self._connecting = True
        notice = self._open_notice("Connect", "Signing in")
        try:
            self._finish_connect(notice)
        finally:
            notice.close()
            self._connecting = False

    def _finish_connect(self, notice: object) -> None:
        previous = self.session
        self._ping_gen += 1
        self._ping_ms = None
        self._ping_known = False
        self._stop_watch()
        self._stop_copy()
        host = self.host.get()
        username = self.username.get()
        password = self.password.get()
        holder: dict[str, object] = {}

        def work() -> None:
            try:
                session = self.session_factory(host, username, password)
                holder["serial"] = session.connect()
                holder["session"] = session
            except Exception as exc:
                holder["error"] = exc

        thread = threading.Thread(
            target=work, name="mipc-connect", daemon=True
        )
        thread.start()
        while thread.is_alive():
            notice.set_text("Signing in")
            try:
                if self._can_pump():
                    self.root.update()
            except tk.TclError:
                return
            time.sleep(0.02)
        error = holder.get("error")
        if isinstance(error, BaseException):
            self._restore_session(previous, _status_text(error))
            return
        session = holder.get("session")
        if session is None:
            self._restore_session(
                previous, "The camera refused the request"
            )
            return
        notice.set_text("Reading the camera")
        try:
            self.root.update_idletasks()
        except tk.TclError:
            return
        hide_in_status(holder.get("serial"))
        # The camera's address too, whatever form an error writes it in.
        hide_in_status(host.strip())
        self.session = session
        self._last_way = [0, 0]
        self._zoom = 1.0
        self._focus = (0.5, 0.5)
        self._signed_password = password
        self.password.set("")
        self._end_browser_sessions()
        save_error = self._remember()
        note = self._load_hardware()
        if getattr(self, "_destroyed", False):
            # Closed during the read: _close already stopped the workers,
            # and nothing may start them again.
            return
        self._load_positions()
        if getattr(self, "_destroyed", False):
            return
        if save_error or note:
            self.status.set(f"Connected, but: {save_error or note}")
        else:
            self.status.set("Connected")
        if (
            self.watch.get()
            and hasattr(session, "stream_url")
            and not self._card
        ):
            notice.set_text("Opening the picture")
            try:
                self.root.update_idletasks()
            except tk.TclError:
                return
            self._start_watch()
        else:
            self._sync_copy()
        if hasattr(session, "stream_url"):
            self._start_ping()

    def _restore_session(self, previous: object, text: str) -> None:
        if getattr(self, "_destroyed", False):
            # Closed during the sign-in: nothing may start again (#267).
            return
        self.session = previous
        self.status.set(text)
        if previous is None:
            return
        # The attempt ended the ping, and with it the keep-awake read: the
        # session still in use gets them back (#262).
        if hasattr(previous, "stream_url") and getattr(previous, "host", None):
            self._start_ping()
        if (
            self.watch.get()
            and hasattr(previous, "stream_url")
            and not self._card
        ):
            self._start_watch()
            return
        self._sync_copy()

    def _enter_connect(self, _event: object) -> str:
        self.connect()
        return "break"

    def change_password(self) -> None:
        if self.session is None:
            self.status.set("Connect first")
            return
        new = self.new_password.get()
        if new != self.confirm_password.get():
            self.status.set("New password does not match")
            return
        old = self.password.get() or self._signed_password
        if not old:
            self.status.set("Type the current password")
            return
        session = self.session
        try:
            self._camera_call(lambda: session.set_password(old, new))
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        self._signed_password = new
        self.password.set(new)
        self.new_password.set("")
        self.confirm_password.set("")
        self._end_browser_sessions()
        self.status.set("Password set")

    def snapshot(self) -> None:
        if self.session is None:
            self.status.set("Connect first")
            return
        session = self.session
        try:
            data = self._camera_call(session.snapshot)
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        from PIL import Image

        try:
            # Only the decoding: PIL raises UnidentifiedImageError (an
            # OSError) for bytes that are not a picture (#143).
            with Image.open(io.BytesIO(data)) as probe:
                probe.load()
        except (OSError, ValueError) as exc:
            self.status.set(f"Snapshot not readable: {len(data)} bytes that are not a picture")
            self._log_move(f"snapshot not readable: {type(exc).__name__}")
            return
        self._show(data)
        self.status.set(f"Snapshot {len(data)} bytes")

    def save(self):
        if not self._jpeg:
            self.status.set("Take a snapshot first")
            return
        path = filedialog.asksaveasfilename(
            parent=self.root,
            defaultextension=".jpg",
            filetypes=[("JPEG", "*.jpg")],
        )
        if not path:
            self.status.set("Save cancelled")
            return
        from pathlib import Path

        try:
            Path(path).write_bytes(self._jpeg)
        except OSError as exc:
            self.status.set(f"Not saved: {_status_text(exc)}")
            return
        self.status.set(f"Saved {path}")

    def nudge(self, tilt_x, tilt_y, speed: tuple[float, float] | None = None):
        """A hand move. ``speed``: what it turns at, when not the stored
        speed: a held button's pieces turn slower (#282)."""
        if self.session is None:
            self.status.set("Connect first")
            return
        now = self._now()
        if self._route is not None:
            # The press ends a Go: no more of its long move goes out, so
            # the press waits only for what was sent (#231).
            self._feed_drop(self._route)
        if self._nudging or self._free_at - now > HAND_AHEAD_S:
            # A press while one is being sent, or while the camera has
            # more than HAND_AHEAD_S of turning queued: it goes out with
            # the next send rather than being dropped (#193). At most
            # two presses wait, so a held key stops soon after release.
            # They go out at the stored speed, ``speed`` dropped: a hold's
            # piece never comes here, since it waits for the send out and
            # refills under HOLD_REFILL_S, below HAND_AHEAD_S (#283 review).
            self._hand_session = self.session
            self._hand_more = (
                _more(self._hand_more[0], tilt_x),
                _more(self._hand_more[1], tilt_y),
            )
            if self._hand_job is None:
                wait = max(0.0, self._free_at - now - HAND_AHEAD_S)
                self._hand_job = self.root.after(
                    max(HAND_POLL_MS, int(wait * 1000)), self._hand_flush
                )
            return
        session = self.session
        # A hand move ends a Go or a Patrol on its way.
        stopped = self._route["going"] if self._route is not None else None
        self._route_cancel()
        if self.patrol.get():
            self.patrol.set(False)
            self._stop_patrol()
        self._nudging = True
        # A batch of presses is only measured from a picture that shows
        # the camera at rest: not the end of a stopped Go (#217 review).
        settled = self._free_at + HANDS_SETTLE_S <= now
        # The picture a new batch is measured from, before the send: the
        # turn shows 0.15 s after the send since #259, and a send can take
        # a second or two (#274).
        before = self._live_thumb() if self._hands is None and settled else None
        reach = self._aim.reach(tilt_x, tilt_y)
        # The picture moves at once; the camera's own shows it about
        # half a second later (#211, #270). The send may take a moment:
        # lead first.
        self._lead_press(max(now, self._free_at), (tilt_x, tilt_y), speed, waiting=True)
        # The open batch must not look while this press goes out: the send
        # runs the window's timers, and that look's picture would show this
        # press too. It looks again once this press has settled (#276).
        if self._hands_job is not None:
            self.root.after_cancel(self._hands_job)
            self._hands_job = None
        send = self._with_slack((tilt_x, tilt_y))
        # Before the send: a Go clicked while it goes out sends after it,
        # and its own way must be the one kept (#217 review).
        self._note_way(send)
        sending = time.perf_counter()
        asked = self._now()
        # The steps the stops let through (#290 review).
        self._room_turn(reach)
        try:
            self._camera_call(lambda: session.nudge(*send))
        except Exception as exc:
            # It may have moved, or not: the count is no longer sure.
            self._lose_aim()
            self._last_way = [0, 0]
            self._hand_drop()
            self._lead_stop()
            self._hands_drop()
            self.status.set(_status_text(exc))
            return
        finally:
            self._nudging = False
            # Sent or not, the camera may be turning for a while yet.
            self._quiet_for(self._step_wait(send))
        # Back: the lead no longer waits for it (#292), and a move answered
        # late is led from its answer (#287 review).
        self._lead.answered(self._now(), late=self._now() - asked > LATE_ANSWER_S)
        turn = self._motor_seconds(send, speed)
        self._free_fast = max(self._now(), self._free_fast) + self._feed_seconds(send)
        if turn is not None:
            # The camera queues moves: this one starts when the last ends.
            self._free_at = max(self._now(), self._free_at) + turn
            self._quiet_for(self._turn_left() + SETTLE_MIN_S)
        shown = self._shown_position(self._now())
        self._aim.add(tilt_x, tilt_y)
        self._note_turn(shown, (tilt_x, tilt_y))
        sent_ms = round((time.perf_counter() - sending) * 1000)
        slack = (send[0] - tilt_x, send[1] - tilt_y)
        self._log_move(
            f"hand step=({tilt_x}, {tilt_y}) aim={self._aim.at} sent={sent_ms}ms"
            + (f" slack={slack}" if slack != (0, 0) else "")
        )
        self._hands_note(reach, send, settled, (reach[0] != tilt_x, reach[1] != tilt_y), before)
        self.status.set(f"Moved (stopped: {stopped})" if stopped else "Moved")

    def _note_turn(
        self, shown: tuple[tuple[float, float] | None, float], step: tuple[int, int]
    ) -> None:
        """A step was sent: the readout follows the turn (#207). ``shown``
        is where the readout was, and the turning left, before the count
        took the step: moves queue, so this one starts there."""
        start, left = shown
        end = self._aim.at
        if start is None or end is None:
            self._turn = None
        else:
            seconds = left
            seconds += self._motor_seconds(step) or 0.0
            self._turn = ((round(start[0]), round(start[1])), end, self._now(), seconds)
        self._refresh_position()

    def _shown_position(self, now: float) -> tuple[tuple[float, float] | None, float]:
        """Where the readout says the camera points, and the seconds of
        turning left, worked out from the motor speed."""
        turn = self._turn
        if turn is None:
            return self._aim.at, 0.0
        start, end, began, seconds = turn
        done = 1.0 if seconds <= 0 else min(1.0, (now - began) / seconds)
        if done >= 1.0 or self._aim.at != end:
            self._turn = None
            return self._aim.at, 0.0
        return (
            (start[0] + (end[0] - start[0]) * done, start[1] + (end[1] - start[1]) * done),
            seconds * (1 - done),
        )

    def _lose_aim(self) -> None:
        """Where the camera points is no longer known: the readout says so."""
        self._aim.lose()
        self._turn = None
        self._refresh_position()

    def _refresh_position(self) -> None:
        shown, _left = self._shown_position(self._now())
        text = position_line(shown, self._zoom)
        if self.position_text.get() != text:
            self.position_text.set(text)
        if self._turn is not None and self._turn_job is None:
            self._turn_job = self.root.after(TURN_TICK_MS, self._turn_tick)

    def _turn_tick(self) -> None:
        self._turn_job = None
        self._refresh_position()

    def _step_done(self, route: dict) -> bool:
        """Whether the picture shows a small step done: the shift it should
        give, to a fraction of a pixel, the same at two looks (#207).

        A step of a few motor steps changes too little of the picture for
        the meter, so it waited the whole SETTLE_MIN_S (3 s) each time.
        """
        scale = self._view_scale
        before = route.get("before")
        live = self._live_thumb()
        if scale is None or before is None or live is None:
            return False
        found = measure_shift(before, live)
        if found is None:
            return False
        seen = subpixel(before, live, found[0], found[1])
        if seen is None:
            return False
        step = route["step"]
        want = (step[0] * scale[0], step[1] * scale[1])
        near = all(
            abs(seen[axis] - want[axis]) <= max(STEP_DONE_PX, STEP_DONE_SHARE * abs(want[axis]))
            for axis in (0, 1)
        )
        last, route["last_look"] = route.get("last_look"), seen
        return (
            near
            and last is not None
            and max(abs(seen[0] - last[0]), abs(seen[1] - last[1])) <= STEP_STEADY_PX
        )

    def _hand_flush(self) -> None:
        """Send the presses that waited for the camera (#193)."""
        self._hand_job = None
        more, self._hand_more = self._hand_more, (0, 0)
        if more != (0, 0) and self.session is self._hand_session:
            self.nudge(*more)

    def _hand_drop(self) -> None:
        """Forget waiting presses: a Go or a new camera replaces them."""
        self._hand_more = (0, 0)
        if self._hand_job is not None:
            self.root.after_cancel(self._hand_job)
            self._hand_job = None

    def _with_slack(self, step: tuple[int, int]) -> tuple[int, int]:
        """A hand step or a Go's correction as sent: plus the gears' play
        on an axis it turns back the other way (#203)."""
        send = list(step)
        for axis in (0, 1):
            way = (step[axis] > 0) - (step[axis] < 0)
            if way and self._last_way[axis] == -way:
                send[axis] += way * self._slack[axis]
        return send[0], send[1]

    def _note_way(self, step: tuple[int, int]) -> None:
        for axis in (0, 1):
            if step[axis]:
                self._last_way[axis] = 1 if step[axis] > 0 else -1

    def _hands_note(
        self,
        step: tuple[int, int],
        send: tuple[int, int],
        settled: bool,
        cut: tuple[bool, bool] = (False, False),
        before: "Image.Image | None" = None,
    ) -> None:
        """Count a hand press, and look again once the picture stands
        still after the last one (#203). ``step`` is what the stops let
        through; ``settled`` says the picture showed the camera at rest
        when the press went out; ``cut`` says on which axis a stop cut it;
        ``before`` is the picture from before the send, which a new batch
        is measured from."""
        if self._view_scale is None or self._route is not None:
            # A Go clicked while the press went out moves the picture too.
            self._hands_drop()
            return
        if self._hands is None:
            # Without a motor speed nothing says when the camera is at rest.
            if not settled or self._speed is None or before is None:
                return
            self._hands = {
                "before": before, "asked": (0, 0), "sent": (0, 0), "presses": 0, "cut": (False, False),
            }
        hands = self._hands
        hands["cut"] = (hands["cut"][0] or cut[0], hands["cut"][1] or cut[1])
        hands["asked"] = (hands["asked"][0] + step[0], hands["asked"][1] + step[1])
        hands["sent"] = (hands["sent"][0] + send[0], hands["sent"][1] + send[1])
        hands["presses"] += 1
        if self._hands_job is not None:
            self.root.after_cancel(self._hands_job)
        wait = self._turn_left() + HANDS_SETTLE_S
        self._hands_job = self.root.after(int(wait * 1000), self._hands_done)

    def _hands_drop(self) -> None:
        self._hands = None
        if self._hands_job is not None:
            self.root.after_cancel(self._hands_job)
            self._hands_job = None

    def _hands_done(self) -> None:
        """Log how far the hand presses turned the picture, in steps."""
        self._hands_job = None
        hands, self._hands = self._hands, None
        scale = self._view_scale
        live = self._live_thumb()
        if hands is None or scale is None or live is None or self._route is not None:
            return
        asked = hands["asked"]
        # Further than the search reaches would read as its edge, and the
        # two pictures must overlap enough to compare (#217 review).
        reach_x, reach_y = abs(asked[0] * scale[0]), abs(asked[1] * scale[1])
        overlap = (THUMB[0] - reach_x) * (THUMB[1] - reach_y) / (THUMB[0] * THUMB[1])
        if self._past_reach(asked) or overlap < 0.5:
            return
        found = measure_shift(hands["before"], live)
        if found is None:
            return
        if found[:2] != (0, 0) and found[2] >= MATCH_TRUST * found[3]:
            # Not clearly the same view moved: the room changed.
            return
        fine = subpixel(hands["before"], live, found[0], found[1]) or found[:2]
        turned = (fine[0] / scale[0], fine[1] / scale[1])
        self._log_move(
            f"  hands turned=({turned[0]:+.1f}, {turned[1]:+.1f}) asked={asked} "
            f"sent={hands['sent']} presses={hands['presses']} "
            f"cost={found[2]:.1f}/{found[3]:.1f}"
        )
        self._count_turned(asked, turned, hands["cut"])

    def _count_turned(
        self,
        asked: tuple[int, int],
        turned: tuple[float, float],
        cut: tuple[bool, bool] = (False, False),
    ) -> None:
        """The count takes the pan the picture showed (#265): a press
        turns 0.8 to 1.3 times its steps, and the picture reads a pan to
        within 0.4 steps of the footage. Not the tilt, whose picture scale
        reads about 12 % more than the footage (#269), and not a pan a stop
        cut: there the stop is where the camera is."""
        if self._aim.at is None or asked[0] == 0 or cut[0]:
            return
        if asked[1] == 0 and abs(turned[1]) > HANDS_FIX_ASIDE:
            # Off on the tilt, which was not pressed: not this turn.
            return
        miss = turned[0] - asked[0]
        if abs(miss) < 1.0 or abs(miss) > max(HANDS_FIX_STEPS, HANDS_FIX_SHARE * abs(asked[0])):
            # Within a step, or further off than a press turns.
            return
        before = self._aim.at[0]
        self._aim.add(round(miss), 0)
        moved = self._aim.at[0] - before
        if moved == 0:
            return
        self._turn = None
        self._refresh_position()
        self._log_move(f"  count follows the pan: {moved:+d}, at {self._aim.at}")

    def _lead_press(
        self,
        start: float,
        step: tuple[int, int],
        speed: tuple[float, float] | None = None,
        waiting: bool = False,
    ) -> None:
        """Lead the shown picture by a hand step sent now (#211).
        ``waiting``: its send is still to come back (#292)."""
        scale = self._view_scale
        if scale is None or not self._live() or self.edit_zones.get():
            # No scale to turn steps into pixels, no picture, or zones
            # drawn over the picture where it really is.
            return
        # A frame waiting to be shown evenly is the picture the lead starts
        # from: it is shown now (#245).
        self._even_flush()
        moved = self._aim.reach(*step)
        seconds = self._motor_seconds(moved, speed) or 0.0
        self._room_measure()
        started = self._lead.started
        if self._lead.leading():
            # Where the shown picture lies: a press that ends this lead
            # begins the next from it (#290 review).
            here = None
            if self._lead_room is not None:
                shift = self._lead.shown_shift()
                here = (self._lead_room[0] - shift[0], self._lead_room[1] - shift[1])
        else:
            # The view kept at rest, or measured by the last lead, if no
            # move went out since (#288).
            here = self._room_at if self._room_still or self._room_measured is not None else None
        self._lead.press(
            start,
            seconds,
            (moved[0] * scale[0], moved[1] * scale[1]),
            self._live_thumb(lead_thumb),
            self._now(),
            waiting=waiting,
        )
        if self._lead.started != started:
            self._lead_room = here
            self._fill_key = None
        # A tick already due is the slow one of a lead waiting for the
        # picture: the new slide gets its own LEAD_TICK_MS ticks, or it is
        # drawn in one hop when that slow tick comes (#255 review).
        if self._lead_job is not None:
            self.root.after_cancel(self._lead_job)
            self._lead_job = None
        # The tick itself, not only the placing: a press the stops refused
        # adds no move, and if the lead ends here, a held picture is shown
        # as the tick would have shown it (#267).
        self._lead_tick()

    def _lead_offset(self) -> tuple[int, int]:
        """Shown pixels to move the picture by now."""
        # First: it also ends a lead the picture never showed.
        ahead = self._lead.ahead(self._now())
        scale = self._lead_scale
        placed = self._placed
        if scale is None or placed is None or not self._lead.active():
            return 0, 0
        width, height = placed[2], placed[3]
        x = max(-LEAD_MOST * width, min(LEAD_MOST * width, ahead[0] * scale[0]))
        y = max(-LEAD_MOST * height, min(LEAD_MOST * height, ahead[1] * scale[1]))
        return round(x), round(y)

    def _lead_place(self) -> None:
        """Put the shown picture where the lead says, and keep it moving."""
        if getattr(self, "_destroyed", False):
            # A press whose send ended with the window closing.
            return
        x, y = self._lead_offset()
        self.stage.coords(
            "picture",
            max(self.stage.winfo_width(), 1) // 2 + x,
            max(self.stage.winfo_height(), 1) // 2 + y,
        )
        self._fill_place(x, y)
        if self._lead.active() and self._lead_job is None and self._placed is not None:
            turning = self._lead.turning(self._now())
            self._lead_job = self.root.after(
                LEAD_TICK_MS if turning else LEAD_IDLE_MS, self._lead_tick
            )

    def _lead_tick(self) -> None:
        self._lead_job = None
        self._lead_place()
        if self._held is not None and not self._lead.leading():
            # The lead ended on its own while the stream was quiet: the
            # camera's newest picture, not the one before its turn (#240),
            # where it is: what the lead still added would slide it in from
            # a press away (#243).
            held, self._held = self._held, None
            self._lead.clear()
            self._present(held)

    def _lead_stop(self) -> None:
        """The shown picture goes back to where the camera's picture is."""
        self._lead.clear()
        if self._lead_job is not None:
            self.root.after_cancel(self._lead_job)
            self._lead_job = None
        held, self._held = self._held, None
        if held is not None and not getattr(self, "_destroyed", False):
            # The camera's newest picture, not the one before its turn.
            self._present(held)
        self._lead_place()

    def _room_turn(self, step: tuple[int, int]) -> None:
        """A move goes out: the view's place in the room is foretold from
        its steps, and found again once the camera is at rest (#288). From
        where the last lead's picture showed the view, if it did: taken now,
        before this move, a Go's say, moves the view on (#290 review)."""
        self._room_measure()
        scale = self._view_scale
        self._room_still = False
        self._room_measured = None
        if self._room_at is None or scale is None:
            return
        # A step turns the picture's content by step * scale: the view
        # moves the other way through the room.
        self._room_at = (self._room_at[0] - step[0] * scale[0], self._room_at[1] - step[1] * scale[1])

    def _room_measure(self) -> None:
        """A lead that ended with its picture showing the turn says where
        that picture lies: that place, not the steps foretold, is where the
        view is (#290 review)."""
        shift = self._lead.ended_shift
        if shift is None or self._lead.leading():
            return
        self._lead.ended_shift = None
        if self._lead_room is not None:
            self._room_measured = (self._lead_room[0] - shift[0], self._lead_room[1] - shift[1])
            self._room_at = self._room_measured
        self._lead_room = None

    def _room_keep(self, data: bytes, width: int, height: int, picture: "Image.Image") -> None:
        """Keep a frame shown at rest in the room, where it is found (#288).
        Found each time, moved or not: the camera may turn by itself. Where
        the room shows it but no place matches (another view, a dark one),
        or where it was only foretold from the steps sent, into ground not
        kept, the room is started again from this frame rather than kept
        wrong (#290 review)."""
        self._room_measure()
        self._room_due = self._now() + ROOM_EVERY_S
        look = lead_thumb(data, width, height)
        mode = fill_grey(picture)
        if mode != self._room_mode:
            # A night picture beside a day room, or the other way.
            self._room.clear()
            self._room_mode = mode
        at = self._room_at
        trusted = self._room_still or self._room_measured is not None
        if at is None or self._room.empty():
            self._room.clear()
            at = (0.0, 0.0)
        else:
            found = self._room.find(look, at)
            if found is not None:
                at = found
            elif self._room.covers(at) or not trusted:
                self._room.clear()
                at = (0.0, 0.0)
        shown = self._picture if self._picture is not None and self._picture.size == picture.size else picture
        self._room.put(shown, look, at)
        self._room_at = at
        self._room_still = True
        self._room_measured = None

    def _fill_place(self, x: int, y: int) -> None:
        """The strips beside a picture the lead moves by (x, y): the room
        where kept, else the picture's edge stretched, never the window's
        background (#288)."""
        from PIL import ImageTk

        placed = self._placed
        frame = self._shown_frame
        if placed is None or frame is None or self._lead_scale is None or frame.size != placed[2:4]:
            self.stage.itemconfigure("fill", state="hidden")
            return
        _left, _top, w, h, crop = placed
        scale = self._lead_scale
        per = (1 / scale[0], 1 / scale[1])
        source_w, source_h = (self._picture.size if self._picture is not None else (w, h))
        if self._lead.leading():
            if self._lead_room is not None:
                shift = self._lead.shown_shift()
                # The shown picture's top-left corner in the room, the crop
                # of a zoomed view counted in.
                self._fill_at = (
                    self._lead_room[0] - shift[0] + crop[0] * THUMB[0] / source_w,
                    self._lead_room[1] - shift[1] + crop[1] * THUMB[1] / source_h,
                )
            else:
                # No view kept to begin from: the edge only (#290 review).
                self._fill_at = None
        elif not self._lead.active():
            self._fill_at = None
        if (x, y) == (0, 0):
            self.stage.itemconfigure("fill", state="hidden")
            return
        at = self._fill_at
        # As deep as the picture moved, in steps of FILL_STEP of it: the
        # bars beside the picture stay as they were, and less is drawn
        # (#290 review).
        steps = (max(1, math.ceil(FILL_STEP * w)), max(1, math.ceil(FILL_STEP * h)))
        deep = (
            min(math.ceil(LEAD_MOST * w), -(-abs(x) // steps[0]) * steps[0]) if x else 0,
            min(math.ceil(LEAD_MOST * h), -(-abs(y) // steps[1]) * steps[1]) if y else 0,
        )
        sides = []
        if x:
            sides.append("right" if x < 0 else "left")
        if y:
            sides.append("bottom" if y < 0 else "top")
        key = (self._draw_count, tuple(sides), None if at is None else (round(at[0], 1), round(at[1], 1)), per, deep)
        if key != self._fill_key:
            self._fill_key = key
            for side in sides:
                depth = deep[0] if side in ("left", "right") else deep[1]
                image = self._room.strip(frame, at, per, side, depth, deep[1])
                photo = self._fill_photos.get(side)
                if photo is None or (photo.width(), photo.height()) != image.size:
                    photo = ImageTk.PhotoImage(image)
                    self._fill_photos[side] = photo
                    self.stage.delete(f"fill_{side}")
                    self.stage.create_image(0, 0, image=photo, anchor="nw", tags=("fill", f"fill_{side}"))
                    # Under the picture: the picture covers what overlaps.
                    self.stage.tag_lower(f"fill_{side}")
                else:
                    photo.paste(image)
        left = max(self.stage.winfo_width(), 1) // 2 - w // 2 + x
        top = max(self.stage.winfo_height(), 1) // 2 - h // 2 + y
        where = {
            "left": (left - deep[0], top - deep[1]),
            "right": (left + w, top - deep[1]),
            "top": (left, top - deep[1]),
            "bottom": (left, top + h),
        }
        for side, (sx, sy) in where.items():
            if side in sides and side in self._fill_photos:
                self.stage.coords(f"fill_{side}", sx, sy)
                self.stage.itemconfigure(f"fill_{side}", state="normal")
            else:
                self.stage.itemconfigure(f"fill_{side}", state="hidden")

    def _number_pad(self, event: tk.Event) -> str | None:
        """A number pad key with Num Lock on: Tk on Windows names it "7",
        like the top row, so the key code tells them apart (#208 review)."""
        move = NUMBER_PAD.get(event.keycode)
        if move is None:
            return None
        return self._arrow(event, move)

    def _arrow(self, event: tk.Event, move: tuple[int, int]) -> str | None:
        if isinstance(event.widget, TYPING_WIDGETS):
            return None
        key = getattr(event, "keysym", None)
        key = key if isinstance(key, str) else None
        # The key's own repeat while held: kept turning, as a held button
        # is, not a Step per repeat (#278).
        held = key is not None and key == self._key_down
        self._key_down = key
        piece = self._hold_piece(*move) if held else None
        if piece is None:
            self.step(move[0], move[1])
        elif piece:
            self._hold_send(move[0], move[1], piece)
        return "break"

    def _arrow_up(self, event: object) -> None:
        """The held key let go, a number pad digit too: its next press is
        a press again, not a repeat. Another key's release, Shift's say,
        leaves a hold going (#279 review)."""
        if getattr(event, "keysym", None) == self._key_down:
            self._key_down = None

    def _arrow_lost(self, _event: object = None) -> None:
        """The keys went to another window: a release may never come."""
        self._key_down = None

    def _step_size(self) -> int:
        text = self.move_step.get().removeprefix("Step ").strip()
        return move_step({"move_step": int(text) if text.isdigit() else None})

    def step(self, x: int, y: int) -> None:
        """Move one chosen step in a direction (-1, 0 or 1 per axis)."""
        # A click, or a hold's first press: not a held piece. A held
        # diagonal's lead with no lead left ends for it, so it is led as a
        # click is (#284 review).
        self._lead.click(self._now())
        size = self._step_size()
        self.nudge(x * size, y * size)

    def _slide_step(self, value: str) -> None:
        """Show the step under the slider, on a whole place: 5 apart."""
        place = min(max(round(float(value)), 0), len(MOVE_STEPS) - 1)
        if float(value) != place:
            self._step_slider.set(place)
        self.move_step.set(f"Step {MOVE_STEPS[place]}")

    def _apply_step(self) -> None:
        size = self._step_size()
        self.move_step.set(f"Step {size}")
        self._step_slider.set(MOVE_STEPS.index(size))
        # Give the keys back to the picture, saved or not: arrows on the
        # slider would change the step, not move the camera.
        self.stage.focus_set()
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                step=size,
            )
        except (OSError, ValueError) as exc:
            self.status.set(_status_text(exc))
            return
        self.status.set(f"Arrows move {size} steps")

    def go_position(
        self, slot: int, done: Callable[[], None] | None = None
    ) -> None:
        """Turn to a stored position, then match the stored view.

        From where the camera points when that is known; otherwise the
        corner first. No trip to the stops on every Go: the camera runs
        a move against a stop for its whole length (#142).
        """
        if self.session is None:
            self.status.set("Connect first")
            return
        spot = self._spots.get(slot)
        if spot is None:
            self.status.set(f"Position {slot} is not stored. Store it first")
            return
        if done is None and self.patrol.get():
            # A Go by hand ends Patrol.
            self.patrol.set(False)
            self._stop_patrol()
        prefix = "Patrol: " if done is not None else ""
        self._route_start(
            spot,
            f"{prefix}Going to position {slot}",
            f"{prefix}At position {slot}",
            done,
            snap=self._stored_view(slot),
            slot=slot,
        )

    def go_home(self) -> None:
        """Turn to the middle of the range Calibrate found."""
        if self.session is None:
            self.status.set("Connect first")
            return
        far = self._aim.far
        if far is None:
            self.status.set(
                "Home is the middle of the pan range: run Measure range (under Store) first"
            )
            return
        if self.patrol.get():
            self.patrol.set(False)
            self._stop_patrol()
        self._route_start(
            (far[0] // 2, self._pan_height(HOME_RAISE)),
            "Going home",
            "At home, the middle of the pan range",
        )

    def restart_camera(self) -> None:
        """Restart the camera; on start it turns through its own range."""
        from mipc_local.hardware import HardwareError
        from mipc_local.settings import RESTART_NOTE

        if self.session is None:
            self.status.set("Connect first")
            return
        allowed = messagebox.askokcancel(
            "Restart camera",
            "Restart the camera? It turns through its range as it starts. "
            "The picture and recording stop for about a minute.",
            parent=self.root,
        )
        if not allowed:
            self.status.set("Restart cancelled")
            return
        self.camera_restarting()
        session = self.session
        try:
            self._camera_call(session.restart)
        except HardwareError as exc:
            # The camera answered and refused: it is not restarting.
            self.status.set(f"Restart refused: {_status_text(exc)}")
            return
        except Exception as exc:
            # A camera that restarts at once can drop the answer.
            self.camera_restarted()
            self.status.set(
                f"{RESTART_NOTE} ({_status_text(exc)}) Then use Find corner."
            )
            return
        self.camera_restarted()
        self.status.set(f"{RESTART_NOTE} Then use Find corner.")

    def camera_restarting(self) -> None:
        """Before any restart: end moves and Patrol."""
        if self.patrol.get():
            self.patrol.set(False)
            self._stop_patrol()
        self._route_cancel()

    def camera_restarted(self) -> None:
        """After a restart was sent: where it points is no longer known."""
        self._lose_aim()
        self._last_way = [0, 0]
        # On start it turns through its whole range.
        self._quiet_for(RESTART_QUIET_S)
        self._log_move("restart sent")

    def find_corner(self) -> None:
        """Turn to the corner, so Store knows where the camera points. No
        picture needed: one move runs out against the stops (#209)."""
        self._start_plan(
            "Finding the corner",
            "At the corner, view raised. Aim the camera, then Store",
            CORNER_PLAN,
        )

    def calibrate(self) -> None:
        """Count from the stops again, without the picture (#209).

        One move down and left, longer than both ranges, ends at the
        mechanical bottom left stops: there the count is 0, 0. Then the
        view is raised to the stored positions' height and turned to the
        middle of the pan range measured before.
        """
        self._start_plan("Calibrating", "Calibrated", CALIBRATE_PLAN)

    def measure_range(self) -> None:
        """Find each stop in the picture: the pan range, the picture scale
        and the motor speed (#133). Watch must run."""
        self._start_plan("Measuring the range", "Range measured", MEASURE_PLAN)
        if self._route is not None:
            self._route["measuring"] = True

    def _start_plan(self, going: str, there: str, plan: tuple[str, ...]) -> None:
        if self.session is None:
            self.status.set("Connect first")
            return
        if self.patrol.get():
            self.patrol.set(False)
            self._stop_patrol()
        self._route_start(None, going, there, plan=list(plan))

    def _store_menu(self) -> None:
        """Pick the slot from a list under Store: nothing to type."""
        if self.session is None:
            self.status.set("Connect first")
            return
        menu = tk.Menu(self.root, tearoff=0)
        for slot in range(1, POSITION_SLOTS + 1):
            menu.add_command(
                label=f"Store this view as position {slot}",
                command=lambda number=slot: self.store_position(number),
            )
        menu.add_separator()
        menu.add_command(
            label="Measure range with the picture (Watch on)",
            command=self.measure_range,
        )
        self._store_choices = menu
        button = self._store_button
        try:
            menu.tk_popup(
                button.winfo_rootx(),
                button.winfo_rooty() + button.winfo_height(),
            )
        finally:
            menu.grab_release()

    def store_position(self, slot: int) -> None:
        if self.session is None:
            self.status.set("Connect first")
            return
        if (
            self._route is not None
            or self._nudging
            or self._hand_more != (0, 0)
            # Sent but still turning: the picture is not the place yet.
            or self._free_at > self._now()
        ):
            self.status.set("Wait until the camera stops, then Store")
            return
        if self._aim.at is None:
            self.status.set(
                "Where the camera points is not known yet. Choose Find "
                "the corner under Store, aim the camera, then Store"
            )
            return
        self._spots[slot] = self._aim.at
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                spots=self._spots,
            )
        except (OSError, ValueError) as exc:
            self.status.set(_status_text(exc))
            return
        snap = self._snap_path(slot)
        view = self._live_thumb()
        with contextlib.suppress(OSError):
            if view is None:
                # An old view would mislead the fine-tune after Go.
                snap.unlink(missing_ok=True)
            else:
                snap.parent.mkdir(parents=True, exist_ok=True)
                view.save(snap)
        note = "" if view is not None else ". No view kept for matching: Watch is off"
        self._log_move(f"stored position {slot} at {self._aim.at}")
        self.status.set(
            f"Position {slot} stored on this PC. Stored: {stored_list(self._spots)}"
            + note
        )

    def _snap_path(self, slot: int) -> Path:
        return Path(self.config_file).parent / "positions" / f"{slot}.png"

    def _live_thumb(
        self, make: "Callable[[bytes, int, int], Image.Image]" = thumb
    ) -> "Image.Image | None":
        if self._last_frame is None or not self._live():
            return None
        try:
            return make(*self._last_frame)
        except ValueError:
            return None

    def _stored_view(self, slot: int) -> "Image.Image | None":
        from PIL import Image

        try:
            with Image.open(self._snap_path(slot)) as image:
                return image.convert("L")
        except OSError:
            return None

    def _route_start(
        self,
        target: tuple[int, int] | None,
        going: str,
        there: str,
        done: Callable[[], None] | None = None,
        plan: list[str] | None = None,
        snap: "Image.Image | None" = None,
        slot: int | None = None,
    ) -> None:
        """Start a move: a plan of phases run one after another (#142).

        The camera queues relative moves and runs each for a time that
        grows with its size, against a stop too. So a stop is sought in
        small steps, each waiting until the picture is still, and the
        seeking ends at the first step that moves nothing:

        "seek_down", "seek_left", "seek_right": small steps toward one
        stop; right also measures the pan range. The ball camera has no
        top stop to seek: tilt is counted up from the bottom (#205).
        "raise", "middle", "target": counted steps out.
        "fine": small moves until the view matches the stored one.
        """
        replaced = self._route["going"] if self._route is not None else None
        # Read before a running route is cancelled, which loses the aim.
        from_verified = (
            self._verified_at is not None and self._verified_at == self._aim.at
        )
        # A route already on its way ends first, so its range comes back;
        # then the plan is chosen from what is known after it.
        self._route_cancel()
        # Arrow presses still waiting would end this move, and a button
        # held down must not step on into it.
        self._hold_stop()
        self._hand_drop()
        # A Go is not led: its picture is judged as it comes (#211).
        self._lead_stop()
        self._hands_drop()
        if plan is None:
            plan = ["target"] if self._aim.at is not None else list(CORNER_PLAN) + ["target"]
        if any(item.startswith("seek") for item in plan) and not self._live():
            self.status.set(
                f"{going}: the camera's place is found in the live picture. "
                "Tick Watch first"
            )
            if done is not None or self.patrol.get():
                # Patrol cannot go on without it: end it, with the reason.
                self.patrol.set(False)
                self._stop_patrol()
            return
        self._route_gen += 1
        old_far = self._aim.far
        if plan[0].startswith("seek") or plan[0] == "home":
            # Where it points is learned again from the stops.
            self._lose_aim()
        if "seek_right" in plan:
            # The old range would clamp the count; it is being relearned.
            self._aim.far = None
        self._route_meter.reset()
        self._route_pct = 0
        self._log_move(
            f"start {going!r} target={target} plan={plan} far={old_far} "
            f"aim={self._aim.at} live={self._live()} speed={self._speed}",
            fresh=True,
        )
        if snap is not None:
            plan.append("fine")
        self._route = {
            "plan": plan,
            "phase": None,
            "item": None,
            "tries": 0,
            "count": 0,
            "target": target,
            "steps": [],
            "going": going,
            "there": there,
            "done": done,
            "old_far": old_far,
            "snap": snap,
            "slot": slot,
            "from_verified": from_verified,
            "from_stops": any(item.startswith("seek") or item == "home" for item in plan),
            "pos": [None, None],
            "out_units": 0,
            "moved_out": 0,
            "durations": {"x": [], "y": []},
            "session": self.session,
        }
        self._route_note = f" (stopped: {replaced})" if replaced else ""
        self._route_busy = self._open_notice("Camera", going, self.stop_route)
        self._route_advance(self._route_gen)

    def _route_say(self, text: str) -> None:
        self.status.set(text + self._route_note)
        if self._route_busy is not None:
            self._route_busy.set_text(text)

    def _close_route_busy(self) -> None:
        busy = self._route_busy
        self._route_busy = None
        if busy is not None:
            busy.close()

    def stop_route(self) -> None:
        """The Stop button: end the move and any Patrol, and say so."""
        route = self._route
        if route is None:
            self._close_route_busy()
            return
        self._route_cancel()
        if route["done"] is not None or self.patrol.get():
            self.patrol.set(False)
            self._stop_patrol()
        self.status.set(
            f"Stopped: {route['going']}. Where the camera points is not "
            "known until Find corner"
        )

    def _quiet_for(self, seconds: float) -> None:
        """Picture changes for this long are the camera's own (#172)."""
        self._turned_until = max(self._turned_until, time.monotonic() + seconds)

    def _route_cancel(self) -> None:
        self._route_gen += 1
        route = self._route
        self._close_route_busy()
        if route is not None:
            self._feed_drop(route)
            unsent = route.get("unsent")
            self._log_move("cancelled" + (f" unsent={unsent}" if unsent else ""))
            # The camera finishes what it was sent, and the picture shows
            # it a moment later.
            self._quiet_for(
                max(self._step_wait(route.get("step") or (0, 0)), self._turn_left() + SETTLE_MIN_S)
            )
            # Stopped half way: where the camera points is not known.
            self._lose_aim()
            self._refresh_position()
            if self._aim.far is None:
                self._aim.far = route["old_far"]
        self._route = None

    def _route_end(self, route: dict, exc: Exception | None = None) -> None:
        self._route = None
        self._feed_drop(route)
        unsent = route.get("unsent")
        self._refresh_position()
        # A step whose call failed may still be turning.
        self._quiet_for(
            max(self._step_wait(route.get("step") or (0, 0)), self._turn_left() + SETTLE_MIN_S)
        )
        self._close_route_busy()
        # The kind, and the reason only where it holds no address, serial
        # or path (#218).
        reason = _log_reason(exc) if exc else ""
        self._log_move(
            (
                (f"end {type(exc).__name__}" + (f": {reason}" if reason else ""))
                if exc
                else "end stopped"
            )
            + (f" unsent={unsent}" if unsent else "")
        )
        if self._aim.far is None:
            # A calibration that did not finish keeps the range it had.
            self._aim.far = route["old_far"]
        if exc is not None:
            self._lose_aim()
            self.status.set(f"{route['going']} failed: {_status_text(exc)}")
        else:
            self.status.set(
                f"{route['going']} stopped: the camera connection changed"
            )
        if route["done"] is not None:
            # Patrol cannot go on: say why, do not loop.
            self.patrol.set(False)
            self._stop_patrol()

    def _route_advance(self, gen: int) -> None:
        """Start the next phase of the plan, or finish."""
        route = self._route
        if gen != self._route_gen or route is None:
            return
        if not route["plan"]:
            self._route_finish(route)
            return
        item = route["plan"].pop(0)
        route["item"] = item
        going = route["going"]
        route["count"] = 0
        route["shifts"] = []
        if item.startswith("seek"):
            route["phase"] = "seek"
            way = item.removeprefix("seek_")
            route["axis"] = "x" if way in ("left", "right") else "y"
            sign = 1 if way in ("right", "up") else -1
            size = CAL_STEP[0] if route["axis"] == "x" else CAL_STEP[1]
            route["seek_step"] = (sign * size, 0) if route["axis"] == "x" else (0, sign * size)
            self._route_say(f"{going}: turning {way} to the stop")
        elif item == "fine":
            route["phase"] = "fine"
            route["tries"] = 0
        elif item == "home":
            route["phase"] = "home"
            far = route["old_far"]
            # Never under HOME_PAN: a range measured short would leave the
            # move short of the left stop (#210 review).
            pan = max(HOME_PAN, far[0] + HOME_MARGIN) if far else HOME_PAN
            route["steps"] = [(-pan, -HOME_TILT)]
            self._route_say(f"{going}: turning to the bottom left stops")
        else:
            route["phase"] = "out"
            pos = self._route_pos(route)
            if item == "raise":
                lift = self._pan_height(HOME_RAISE)
                route["steps"] = steps_to(0, lift)
                self._route_say(f"{going}: raising the view")
            elif item == "middle":
                far = self._aim.far or (0, None)
                # One move: its pieces chain with no stop between, where
                # halves of STEP_X each waited out a settle (#280).
                there = (far[0] // 2 - pos[0], self._pan_height(HOME_RAISE) - pos[1])
                route["steps"] = [there] if there != (0, 0) else []
                if route.get("measuring"):
                    route["there"] = (
                        f"Range measured: pan 0 to {far[0]} steps, tilt counted "
                        "up from the bottom stop. At the middle"
                    )
                elif far[0]:
                    route["there"] = (
                        "Calibrated from the bottom left stops, without the "
                        f"picture. At the middle of pan 0 to {far[0]}"
                    )
                else:
                    route["there"] = (
                        "Calibrated from the bottom left stops, without the "
                        "picture. Measure range (under Store) to know the middle"
                    )
                self._route_say(f"{going}: going to the middle")
            else:
                at = self._aim.at or (0, 0)
                target = route["target"]
                far = self._aim.far
                if far is not None:
                    # A position stored before Calibrate, or under an
                    # older range, may lie past a stop: aim at the stop,
                    # not into it (#168 review).
                    target = (
                        min(max(target[0], 0), far[0]),
                        max(target[1], 0) if far[1] is None else min(max(target[1], 0), far[1]),
                    )
                route["aimed"] = target
                dx = target[0] - at[0]
                dy = target[1] - at[1]
                if far is not None and self._speed is not None:
                    # One smooth move (#167): the range bounds it, and the
                    # wait grows with it at the measured speed.
                    route["steps"] = [(dx, dy)] if (dx, dy) != (0, 0) else []
                else:
                    route["steps"] = steps_to(dx, dy)
                self._route_say(going)
        self._log_move(f"phase {item}")
        self._route_next(gen)

    def _pan_height(self, otherwise: int) -> int:
        """The tilt, up from the bottom stop, to look for the left and
        right stops at, and home.

        A pan shows only where the view has things in it. The owner's
        ball camera has no top stop to halve a range from; halfway up
        what it reached looked at a plain ceiling, where both pan steps
        read as no move and Calibrate failed (#205). The stored positions
        are where the owner looks at the room: the highest of them, when
        there are any. Not lower: the first step up from the bottom stop
        turns only part of a step, and low down is the desk, where a pan
        does not show either (#135, #206 review).
        """
        if not self._spots:
            return otherwise
        return max(spot[1] for spot in self._spots.values())

    def _keep_matched(self, route: dict) -> str:
        """Keep where the corrections matched as the stored position.

        The view says where the position is; the count said otherwise.
        Kept, the next Go there is one move with nothing to correct
        (#171). The stored view stays: it is what was matched.

        A wrong count would be kept too, so only a Go that started where
        the picture had confirmed the camera, with Track off, counts;
        and only when the Go before it needed the same correction. A
        dropped step happens once; a position stored off is off every
        time (#173 review).
        """
        slot = route.get("slot")
        at = self._aim.at
        aimed = route.get("aimed")
        if slot is None or at is None or aimed is None:
            return ""
        if not route.get("from_verified") or self.motion_track.get():
            self._pending_keep.pop(slot, None)
            return ""
        fix = (at[0] - aimed[0], at[1] - aimed[1])
        seen = self._pending_keep.get(slot)
        self._pending_keep[slot] = fix
        self._log_move(f"  position {slot} needed {fix}")
        # A small fix must agree within a step: any two within 6 would do.
        # Either one small is enough: (1, 0) then (5, 0) is no agreement.
        sizes = [abs(fix[0]), abs(fix[1])] + ([abs(seen[0]), abs(seen[1])] if seen else [])
        agree = KEEP_AGREE_SMALL if min(max(sizes[:2]), max(sizes[2:] or sizes[:2])) <= ANCHOR_STEPS else KEEP_AGREE
        if seen is None or max(abs(seen[0] - fix[0]), abs(seen[1] - fix[1])) > agree:
            return ""
        old = self._spots.get(slot)
        self._spots[slot] = at
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                spots=self._spots,
            )
        except (OSError, ValueError) as exc:
            # Not kept means not kept: the old position stays in use too.
            if old is None:
                self._spots.pop(slot, None)
            else:
                self._spots[slot] = old
            return f". Not kept: {_status_text(exc)}"
        del self._pending_keep[slot]
        self._log_move(f"  kept position {slot} at {at}")
        return "; kept, so the next Go lands there in one move"

    def _route_pos(self, route: dict) -> list[int]:
        """Where the camera points in this route, 0 where not yet known."""
        if self._aim.at is not None:
            return list(self._aim.at)
        return [route["pos"][0] or 0, route["pos"][1] or 0]

    def _route_finish(self, route: dict) -> None:
        self._route = None
        self._refresh_position()
        self._close_route_busy()
        there = route["there"]
        if route.get("matched") and route.get("tries"):
            there += ", matched to the stored view"
        elif route["snap"] is not None and not route.get("matched"):
            there += f", view not matched ({route.get('fine_why', 'no live picture')})"
        if route["out_units"] and not route.get("judged"):
            there += " (counted, not seen: Watch is off)"
        if (
            route["out_units"] >= MOVED_UNITS
            and not route["moved_out"]
            and route.get("judged")
        ):
            # The steps went out, but the picture never moved: say so
            # rather than claim the camera is there.
            there = (
                f"{route['going']}: steps sent, but the picture did not move. "
                "The camera may still be busy; try again in a minute"
            )
            self._lose_aim()
        at, aimed = self._aim.at, route.get("aimed")
        if at is not None and aimed is not None and route.get("matched"):
            off = (at[0] - aimed[0], at[1] - aimed[1])
            trusted = route.get("from_verified") or route.get("from_stops")
            if not trusted and off != (0, 0) and max(abs(off[0]), abs(off[1])) <= ANCHOR_STEPS:
                # From a place the picture never confirmed, the count holds
                # the motor's own error of a step or two: the stored view
                # says better where the camera is (#199). From a confirmed
                # place the count is right and the stored position may be
                # off, which the keep logic learns (#200 review).
                self._aim.at = aimed
                self._anchored = route.get("slot")
                self._log_move(f"  count set to the stored position {aimed}, was {at}")
            elif route.get("tries"):
                there += self._keep_matched(route)
        # A match that needed no correction confirms the count; one that
        # did may mean the count is off, so it confirms nothing (#173
        # review): only a stored position off by the same amount from
        # confirmed places, twice, is kept.
        confirmed = bool(
            route.get("matched")
            and not route.get("tries")
            # Its own stored numbers set the count: a Go back to the same
            # slot matches by that, not by the count (#200 review).
            and (route.get("slot") is None or route.get("slot") != self._anchored)
        ) or bool(route.get("from_stops"))
        if confirmed:
            self._anchored = None
        self._verified_at = self._aim.at if confirmed else None
        self._log_move(f"done {there!r} aim={self._aim.at}")
        self.status.set(there + self._route_note)
        if route["done"] is not None:
            route["done"]()

    def _route_next(self, gen: int) -> None:
        route = self._route
        if gen != self._route_gen or route is None:
            return
        if self.session is None or self.session is not route["session"]:
            # The camera this move was for is gone.
            self._route_end(route)
            return
        phase = route["phase"]
        if phase == "fine":
            step = self._fine_step(route)
            if step is None:
                self._route_advance(gen)
                return
        elif phase == "seek":
            step = route["seek_step"]
        elif route["steps"]:
            step = route["steps"].pop(0)
        elif phase == "home":
            # The move ran out against the stops: there is the corner.
            self._at_corner(route)
            self._route_advance(gen)
            return
        else:
            self._route_advance(gen)
            return
        # The view before the step, to see how far it moved, and no look
        # left over from the step before (#208 review).
        route["before"] = self._live_thumb()
        route.pop("last_look", None)
        # Before the send: the turn shows about 0.18 s after it, and an
        # answer can take up to 2 s. The timer needs the still frames
        # before the turn (#281 review).
        route["turn"] = TurnTimer()
        session = route["session"]
        # A correction of a step or two that turns back would go into the
        # gears' play and not move the view at all (#203: 22:51:35).
        send = self._with_slack(step) if phase == "fine" else step
        # A pan that turns back first takes up the gears' play, which the
        # picture does not show: its time is that much short (#281 review).
        route["play"] = SLACK_STEPS[0] if self._last_way[0] * send[0] < 0 else 0
        # A long move goes out in pieces, so Stop can end it (#231).
        pieces = self._pieces(send)
        # Before the send, as for a hand press: Stop and an arrow clicked
        # while this goes out send after it (#217 re-review).
        self._note_way(send)
        speed = HOME_SPEED if phase == "home" and self._speed is None else None
        seconds = self._motor_seconds(send, speed)
        fast = self._feed_seconds(send)
        # Each piece takes its share of the whole line's time: a piece of a
        # steep line can round to a flat one (#232 review), and a flat
        # line's pieces are all flat (_pieces).
        share = math.hypot(*pieces[0]) / math.hypot(*send)
        # The first piece is counted before the send, as each later one is:
        # Stop or a new Go clicked while it goes out leaves the camera
        # turning it (#239 review).
        counted = (self._free_at, self._free_fast)
        if seconds is not None:
            self._free_at = max(self._now(), self._free_at) + seconds * share
        self._free_fast = max(self._now(), self._free_fast) + fast * share
        self._room_turn(pieces[0])
        try:
            self._camera_call(lambda: session.nudge(*pieces[0]))
        except Exception as exc:
            self._last_way = [0, 0]
            if gen == self._route_gen:
                self._route_end(route, exc)
            return
        if gen != self._route_gen:
            return
        # Sent, and still this route's: the whole move is counted below.
        self._free_at, self._free_fast = counted
        route["step"] = step
        # The camera queues moves: this one ends after whatever is still
        # turning, a stopped Go's move too (#210 review).
        ahead = self._turn_left()
        route["ahead"] = ahead
        ahead_fast = max(0.0, self._free_fast - self._now())
        self._free_fast = self._now() + ahead_fast + fast
        if seconds is not None:
            self._free_at = self._now() + ahead + seconds
        if len(pieces) == 1:
            route["turn"].sent_all(self._now())
        if len(pieces) > 1:
            route["feed"] = pieces[1:]
            route["fed"] = pieces[0]
            route["fed_from"] = self._now() + ahead
            route["feed_speed"] = speed
            route["feed_rate"] = fast / math.hypot(*send)
            # Paced from when the camera may be free at the fastest: the
            # count's own wait errs long, and a piece sent late leaves the
            # camera waiting (#232 review). A queue end kept at that speed,
            # not the count's scaled by the pan's: a tilt queued before
            # would be cut as a pan is (#234).
            route["fed_until"] = self._now() + ahead_fast + fast * share
            self._feed_later(gen)
            if self._hand_more != (0, 0):
                # An arrow clicked while the first piece went out waits for
                # the camera: it ends the Go, so no more of it goes out
                # (#239 re-review).
                self._feed_drop(route)
        if phase == "home":
            route["home_wait"] = HOME_WAIT_SHARE * (ahead + (seconds or 0.0)) + HOME_WAIT_EXTRA_S
        if self._aim.at is not None:
            shown = self._shown_position(self._now())
            self._aim.add(*step)
            self._note_turn(shown, step)
        else:
            for axis in (0, 1):
                if route["pos"][axis] is not None:
                    route["pos"][axis] = max(0, route["pos"][axis] + step[axis])
        if phase == "out":
            route["out_units"] += max(abs(step[0]), abs(step[1]))
        route["seen"] = 0
        route["motion"] = []
        slack = (send[0] - step[0], send[1] - step[1])
        self._log_move(
            f"{route['item']} step={step} aim={self._aim.at} pos={route['pos']}"
            + (f" slack={slack}" if slack != (0, 0) else "")
        )
        self._settle(gen, self._now(), False, None)

    def _pieces(self, send: tuple[int, int]) -> list[tuple[int, int]]:
        """A route move as it goes out: whole, or in pieces of about
        FEED_PIECE_S of turning (#231)."""
        seconds = self._feed_seconds(send)
        if seconds <= FEED_LONGEST_S:
            return [send]
        count = math.ceil(seconds / FEED_PIECE_S)
        x, y = send
        if 0 < abs(y) * PAN_TILT_RATIO <= abs(x):
            # A flat line in flat pieces: each piece's pan is at least
            # PAN_TILT_RATIO times its tilt, so none rounds to a steep one,
            # which the camera turns at the tilt's speed (#239 review).
            tilts = split(0, y, count)
            spare = split(abs(x) - PAN_TILT_RATIO * abs(y), 0, count)
            way = 1 if x > 0 else -1
            pieces = [
                (way * (PAN_TILT_RATIO * abs(tilt) + more), tilt)
                for (_, tilt), (more, _) in zip(tilts, spare)
            ]
        else:
            pieces = split(x, y, count)
        return [piece for piece in pieces if piece != (0, 0)]

    def _feed_seconds(self, step: tuple[int, int]) -> float:
        return self._motor_seconds(step, FEED_SPEED) or 0.0

    def _feed_later(self, gen: int) -> None:
        """Send the next piece while the camera still turns the last."""
        route = self._route
        wait = route["fed_until"] - FEED_AHEAD_S - self._now() if route else 0.0
        self.root.after(max(1, int(wait * 1000)), lambda: self._route_feed(gen))

    def _route_feed(self, gen: int) -> None:
        """The next piece of a long move (#231)."""
        route = self._route
        if gen != self._route_gen or route is None or not route.get("feed"):
            return
        session = route["session"]
        if self.session is None or self.session is not session:
            # The camera this move was for is gone.
            self._route_end(route)
            return
        feed = route["feed"]
        piece = feed.pop(0)
        turn = route.get("turn")
        # Counted before the send: Stop clicked while it goes out keeps it.
        route["fed"] = (route["fed"][0] + piece[0], route["fed"][1] + piece[1])
        route["fed_until"] = (
            max(route["fed_until"], self._now()) + route["feed_rate"] * math.hypot(*piece)
        )
        self._room_turn(piece)
        try:
            self._camera_call(lambda: session.nudge(*piece))
        except Exception as exc:
            self._last_way = [0, 0]
            if gen == self._route_gen:
                self._route_end(route, exc)
            return
        if not feed and turn is not None:
            turn.sent_all(self._now())
        # The same move still going out: a step that settled while this
        # piece was out may have started a feed of its own (#232 review).
        if gen == self._route_gen and route.get("feed") is feed and feed:
            self._feed_later(gen)

    def _feed_drop(self, route: dict) -> None:
        """The rest of a long move is not sent: the camera stops once the
        pieces sent end (#231)."""
        unsent = route.pop("feed", None)
        if not unsent:
            return
        sent = route["fed"]
        seconds = self._motor_seconds(sent, route["feed_speed"])
        end = route["fed_until"]
        if seconds is not None:
            end = max(end, route["fed_from"] + seconds)
        self._free_at = min(self._free_at, end)
        self._free_fast = min(self._free_fast, route["fed_until"])
        # The step is what was sent: the waits after it are for that.
        route["step"] = sent
        route["unsent"] = (sum(piece[0] for piece in unsent), sum(piece[1] for piece in unsent))

    def _step_wait(self, step: tuple[int, int]) -> float:
        """The least time a step takes to show done in the picture: the
        motor's time and the picture's lag, once the speed is known."""
        if self._motor_seconds(step) is None or self._speed is None:
            # SETTLE_MIN_S already allows for the picture's lag.
            return SETTLE_MIN_S
        # The lag goes on the motor's time at the cap: a speed that still
        # errs low (Measure range's 43) already waits past the picture, so
        # nothing waits longer than before the speed is learned (#221).
        capped = self._motor_seconds(step, (PAN_MOST, self._speed[1])) or 0.0
        return max(SETTLE_MIN_S, self._step_time(step), capped + 0.5 + PICTURE_LAG_S)

    def _step_time(self, step: tuple[int, int]) -> float:
        """How long the motor turns for a step, without the picture lag."""
        seconds = self._motor_seconds(step)
        if seconds is None:
            return SETTLE_MIN_S
        return max(SEEN_MIN_S, seconds + 0.5)

    def _motor_seconds(
        self, step: tuple[int, int], speed: tuple[float, float] | None = None
    ) -> float | None:
        """How long the camera turns for a step, or None without a speed.

        It turns both axes along one straight line and ends them together.
        Sent the pan and tilt speeds 48 and 16, a line steeper than one
        tilt step in PAN_TILT_RATIO runs at the tilt's speed along its
        length, a flatter one at the pan's: the owner's footage shows
        (60, 27) in 2.1 s and (350, 5) at the pan's speed (#210 review).
        """
        speed = speed or self._speed
        if speed is None:
            return None
        x, y = abs(step[0]), abs(step[1])
        along = speed[1] if y * PAN_TILT_RATIO > x else speed[0]
        return math.hypot(x, y) / along

    def _turn_left(self) -> float:
        """Seconds the camera still has queued, as counted here."""
        return max(0.0, self._free_at - self._now())

    def _settle(
        self, gen: int, started: float, moved: bool, still_since: float | None
    ) -> None:
        """Wait until the camera stops; note whether the picture moved."""
        route = self._route
        if gen != self._route_gen or route is None:
            return
        now = self._now()
        waited = now - started
        # A long move still going out is judged once all of it is sent.
        sent = not route.get("feed")
        if route["phase"] == "home":
            # Timed, not seen: the corner needs no picture (#209).
            if sent and waited >= route["home_wait"]:
                route["took"] = waited
                self._settled(gen, True, judged=False)
                return
            self.root.after(
                SETTLE_POLL_MS,
                lambda: self._settle(gen, started, moved, still_since),
            )
            return
        # Behind whatever the camera still had to turn when it was sent.
        ahead = route.get("ahead", 0.0)
        least = self._step_wait(route["step"]) + ahead
        if not self._live():
            if route["phase"] == "seek":
                # A stop is only seen in the picture: without it every
                # step would look like a move, into the stop. A short
                # stall of the stream is waited out (#218).
                if now - self._frame_at >= SEEK_STALL_S:
                    self._route_end(
                        route,
                        RouteError("the picture is gone. Tick Watch and try again"),
                    )
                    return
            # No picture to wait for: the motor's time, without its lag.
            elif sent and waited >= max(BLIND_WAIT_S, max(SETTLE_MIN_S, self._step_time(route["step"])) + ahead):
                route["took"] = waited
                self._settled(gen, True, judged=False)
                return
        else:
            route["seen"] = max(route.get("seen", 0), self._route_pct)
            if self._route_pct >= PAN_SHARE:
                moved = True
                still_since = None
                route["motion"].append(waited)
            elif still_since is None:
                still_since = now
            still = still_since is not None and now - still_since >= SETTLE_STILL_S
            # The floor is for a picture that has not shown the move yet.
            # Once it has, the meter going quiet says the move ended: only
            # the motor's own time is left to wait (#193).
            floor = least
            step_time = self._step_time(route["step"]) + ahead
            if (
                moved
                and still
                and step_time <= waited < least
                and self._shows_step(route)
            ):
                # Something else in the room can trip the meter; only the
                # step's own shift in the picture ends early (#194 review).
                floor = waited
            elif (
                route["phase"] == "fine"
                and still
                and SEEN_MIN_S <= waited < least
                and self._step_done(route)
            ):
                # A small correction: its own shift, steady (#207).
                floor = waited
            route["took"] = waited
            if sent and (waited >= least + SETTLE_MAX_S or (waited >= floor and still)):
                self._settled(gen, moved)
                return
        self.root.after(
            SETTLE_POLL_MS,
            lambda: self._settle(gen, started, moved, still_since),
        )

    def _settled(self, gen: int, moved: bool, judged: bool = True) -> None:
        route = self._route
        if gen != self._route_gen or route is None:
            return
        if route.get("unsent"):
            # An arrow cut this move, and the arrows waiting cancelled out,
            # so none ended it: it did not arrive (#241 review).
            self.stop_route()
            return
        phase = route["phase"]
        axis = route.get("axis")
        shift = self._shift_from(route.get("before")) if judged else None
        if shift is not None:
            dx, dy, cost, still = shift
            trusted = cost < MATCH_TRUST * still
            # Past the search's reach the two views do not overlap: a match
            # may still confirm a move the meter missed (a camera that did
            # not move matches untrusted), but never deny one (#222). A
            # seek's steps are sized to stay inside the reach, and its
            # stop verdict needs the match (#223 review).
            past = phase != "seek" and self._past_reach(route["step"])
            if trusted:
                # The picture says more than the share: it also says how
                # far. An untrusted match (a flat or noisy view) says
                # nothing, so the share's verdict stands (#140).
                step = route["step"]
                along = dx if abs(step[0]) >= abs(step[1]) else dy
                seen = abs(along) >= MIN_SHIFT_PX
                moved = (moved or seen) if past else seen
                if phase == "seek" and moved:
                    route["shifts"].append(dx if axis == "x" else dy)
            elif (
                phase == "seek"
                and not moved
                # Not across the axis too: a real step on the plain ceiling
                # matched with junk there (18:05, 5th step up, #205). Noise
                # never matched under 0.908 of no shift (#194 review).
                and cost < SEEK_LOOSE * still
                and self._agrees(route["shifts"], dx if axis == "x" else dy)
            ):
                # A plain view (a ceiling, a wall) changes little of the
                # picture and matches loosely, but a shift the same as
                # the sweep's own steps is a step. At a stop nothing
                # moves: the shift is 0 and agrees with nothing (#192).
                moved = True
                route["shifts"].append(dx if axis == "x" else dy)
        turn = route.get("turn")
        route["turned"] = turn.seconds() if turn is not None else None
        self._log_move(
            f"  settled moved={moved} peak_share={route.get('seen', 0)}% "
            f"motion_s={self._motion_span(route):.1f} "
            + (f"turned={route['turned']:.2f}s " if route["turned"] else "")
            + (f"first={route['motion'][0]:.1f}s " if route.get("motion") else "")
            + f"took={route.get('took', 0.0):.1f}s "
            + (f"shift=({shift[0]},{shift[1]}) cost={shift[2]:.1f}/{shift[3]:.1f} " if shift else "")
            + f"live={self._live()}"
        )
        if moved and phase == "out" and route.get("item") in ("target", "middle"):
            self._learn_pan_speed(route)
        if phase == "out" and judged:
            route["judged"] = True
            if moved:
                route["moved_out"] += 1
        if phase == "seek":
            if not moved:
                self._route_stopped(gen)
                return
            span = self._motion_span(route)
            if span > 0:
                route["durations"][axis].append(span)
            route["count"] += 1
            if route["count"] >= CAL_MAX_STEPS:
                self._route_end(
                    route,
                    RouteError(
                        "no stop found. Something in the picture may keep "
                        "moving: try again when the room is still"
                    ),
                )
                return
        self._route_next(gen)

    def _shows_step(self, route: dict) -> bool:
        """Whether the picture shows this step's turn: a trusted shift."""
        shift = self._shift_from(route.get("before"))
        if shift is None:
            return False
        dx, dy, cost, still = shift
        step = route["step"]
        if self._past_reach(step):
            # Such a step waits its full time (#221 re-review).
            return False
        along = dx if abs(step[0]) >= abs(step[1]) else dy
        return cost < MATCH_TRUST * still and abs(along) >= MIN_SHIFT_PX

    def _past_reach(self, step: tuple[int, int]) -> bool:
        """Whether a step moves the picture further than the search
        reaches, at the known scale: a match between the pictures before
        and after it is between two views that do not overlap, and says
        nothing about the step (#221, #222)."""
        scale = self._view_scale
        return scale is not None and (
            abs(step[0] * scale[0]) > MAX_DX - 4 or abs(step[1] * scale[1]) > MAX_DY - 2
        )

    @staticmethod
    def _agrees(shifts: list[int], shift: int) -> bool:
        """Whether a shift is like the sweep's measured steps so far."""
        if not shifts:
            return False
        middle = sorted(shifts)[len(shifts) // 2]
        return shift * middle > 0 and abs(shift - middle) <= abs(middle) / 2

    def _learn_pan_speed(self, route: dict) -> None:
        """Take the pan speed from a long flat move, timed stop to stop in
        the picture (#220, #280). The move to the middle, from the stops,
        sets it at once: that is what Calibrate is for. Go moves refine it."""
        step = route["step"]
        x, y = abs(step[0]), abs(step[1])
        seconds = route.get("turned")
        if self._speed is None or x < SPEED_FROM_STEPS or y * PAN_TILT_RATIO > x:
            return
        middle = route.get("item") == "middle"
        if not seconds:
            if middle:
                # Calibrate's reason to run: say why the speed stays.
                self._log_move(f"  pan speed kept at {self._speed[0]:.1f}: the picture did not show the turn whole")
            return
        seen = math.hypot(x - route.get("play", 0), y) / seconds
        if not SPEED_RANGE[0] <= seen <= SPEED_RANGE[1]:
            if middle:
                self._log_move(f"  pan speed kept at {self._speed[0]:.1f}: the middle read {seen:.1f} steps/s")
            return
        if middle:
            self._pan_seen = [seen]
        else:
            self._pan_seen = (self._pan_seen + [seen])[-SPEED_SEEN:]
            if len(self._pan_seen) < SPEED_LEAST_SEEN:
                return
        pan = min(round(statistics.median(self._pan_seen), 1), PAN_MOST)
        if abs(pan - self._speed[0]) <= 0.05 * self._speed[0]:
            return
        speed = (pan, self._speed[1])
        self._speed = speed
        self._log_move(f"  pan speed {pan} steps/s from {len(self._pan_seen)} long moves")
        with contextlib.suppress(OSError, ValueError):
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                speed=speed,
            )

    @staticmethod
    def _motion_span(route: dict) -> float:
        times = route.get("motion") or []
        return times[-1] - times[0] if len(times) >= 2 else 0.0

    def _at_corner(self, route: dict) -> None:
        """The home move is done: the camera is at the bottom left stops."""
        route["pos"] = [0, 0]
        self._aim.at = (0, 0)
        self._log_move("  at the corner: count 0, 0")

    def _route_stopped(self, gen: int) -> None:
        """A seek step moved nothing: that axis is at its stop."""
        route = self._route
        item = route["item"]
        axis = route["axis"]
        index = 0 if axis == "x" else 1
        size = CAL_STEP[index]
        self._log_move(f"  stop {item} after {route['count']} moving steps")
        if item == "seek_down":
            # The tilt's picture scale, from the way down: there is no top
            # to sweep up to (#205). Down steps shift the picture up. The
            # first step turns only part of a step after the camera last
            # went the other way, so it does not count, and fewer than
            # DOWN_SCALE_STEPS others keep the scale already learned
            # (#206 review: 0.80 against 1.2 from a short sweep).
            down = [-n for n in route["shifts"]][1:]
            if len(down) >= DOWN_SCALE_STEPS:
                k = self._sweep_scale(down, size, MAX_DY)
                if k is not None:
                    route["k_y"] = k
        if item in ("seek_down", "seek_left"):
            route["pos"][index] = 0
            if None not in route["pos"]:
                self._aim.at = (route["pos"][0], route["pos"][1])
            self._route_advance(gen)
            return
        # Up or right: the count is the range; the picture sizes only the
        # last step, which ran into the stop part way (#140).
        reach = max(0, route["count"] * size - size // 2)
        k = self._sweep_scale(
            route["shifts"], size, MAX_DX if axis == "x" else MAX_DY
        )
        if k is not None:
            route["k_" + axis] = k
            if route["count"] and route["shifts"]:
                part = min(size, max(0, round(route["shifts"][-1] / k)))
                reach = (route["count"] - 1) * size + part
        if reach <= 0:
            self._route_end(
                route,
                RouteError(
                    f"no movement seen turning {item.removeprefix('seek_')}. "
                    "Check that Watch shows the room, then try again"
                ),
            )
            return
        self._log_move(f"  range {axis} {reach}")
        route["pos"][index] = reach
        route["far_" + axis] = reach
        if axis == "y":
            self._route_advance(gen)
            return
        far = (route["far_x"], None)
        self._aim.far = far
        self._aim.at = (route["pos"][0], route["pos"][1])
        scale = None
        known = self._view_scale or (None, None)
        k_x = route.get("k_x") or known[0]
        k_y = route.get("k_y") or known[1]
        if k_x and k_y:
            # One learned now and one from before: neither is dropped.
            scale = (k_x, k_y)
            self._view_scale = scale
        speed = self._measured_speed(route)
        if speed is not None:
            self._speed = speed
        self._log_move(f"  view scale {scale} speed {speed}")
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                far=far,
                scale=scale,
                speed=speed,
            )
        except (OSError, ValueError) as exc:
            self._route_end(route, exc)
            return
        self._route_advance(gen)

    @staticmethod
    def _measured_speed(route: dict) -> tuple[float, float] | None:
        """Steps per second from how long the picture moved per step.

        The meter holds a change for one to two seconds after it ends.
        Only half a second comes off each span: the speed then errs low
        and the waits long, never short, which would queue moves.
        """
        found = []
        for axis, size in (("x", CAL_STEP[0]), ("y", CAL_STEP[1])):
            spans = sorted(s - 0.5 for s in route["durations"][axis] if s > 0.7)
            if not spans:
                return None
            found.append(size / spans[len(spans) // 2])
        return (found[0], found[1])

    def _shift_from(
        self, before: "Image.Image | None"
    ) -> tuple[int, int, float, float] | None:
        now = self._live_thumb()
        if before is None or now is None:
            return None
        return measure_shift(before, now)

    def _fine_step(self, route: dict) -> tuple[int, int] | None:
        """A small move toward the stored view, or None when done.

        Each move must bring the view closer; one that does not (a scale
        learned before Flip changed, a wrong match) ends the fine-tune.
        "Matched" is said only after a measured match.
        """
        scale = self._view_scale
        if scale is None or route["snap"] is None:
            route["fine_why"] = "run Measure range (under Store) to learn the picture scale"
            return None
        shift = self._shift_from(route["snap"])
        if shift is None:
            route["fine_why"] = "no live picture"
            return None
        dx, dy, cost, still = shift
        error = max(abs(dx), abs(dy))
        self._log_move(f"  fine dx={dx} dy={dy} cost={cost:.1f} still={still:.1f}")
        if error <= 1 or (error <= MATCH_NEAR_PX and route["tries"]):
            # A thumbnail pixel is most of a step: the fraction says
            # whether a whole step is still to go, once (#199).
            rest = self._rest(route, dx, dy)
            left = max(abs(rest[0]), abs(rest[1])) if rest is not None else 0.0
            if route.get("tweaked"):
                before = route["rest_was"]
                moved = rest is None or before is None or max(
                    abs(rest[0] - before[0]), abs(rest[1] - before[1])
                ) > SUB_SLACK
                if not moved:
                    # The picture did not move: the motor let the small
                    # step go, so the count takes it back (#200 review).
                    tweak = route["tweak"]
                    self._aim.add(-tweak[0], -tweak[1])
                    self._log_move(f"  fine: the camera did not take {tweak}; count {self._aim.at}")
                elif error > 1 or left > route["rest_before"] + SUB_SLACK:
                    # A motor that overshoots small moves would otherwise
                    # be called matched (#200 review).
                    self._log_move("  fine: the last step did not bring it closer")
                    route["fine_why"] = "the last correction did not bring it closer"
                    return None
                route["matched"] = True
                return None
            tweak = self._tweak(rest)
            if tweak is None:
                route["matched"] = True
                return None
            route["tweaked"] = True
            route["tweak"] = tweak
            route["rest_was"] = rest
            route["rest_before"] = left
            route["tries"] += 1
            return tweak
        if cost >= MATCH_TRUST * still:
            # Not clearly the stored view: leave it where it is.
            route["fine_why"] = "the view looks different from the stored one"
            return None
        last = route.get("fine_error")
        if last is not None and error >= last:
            self._log_move("  fine: not closer, stopped")
            route["fine_why"] = "a correction did not bring it closer"
            return None
        if route["tries"] >= FINE_TRIES:
            route["fine_why"] = f"still {error} px off after {FINE_TRIES} corrections"
            return None
        route["fine_error"] = error
        step = (
            max(-FINE_STEP[0], min(FINE_STEP[0], round(-dx / scale[0]))),
            max(-FINE_STEP[1], min(FINE_STEP[1], round(-dy / scale[1]))),
        )
        if step == (0, 0):
            return None
        route["tries"] += 1
        return step

    def _rest(self, route: dict, dx: int, dy: int) -> tuple[float, float] | None:
        """How many steps are left to the stored view, measured to a
        fraction of a pixel, or None without a picture to measure."""
        live = self._live_thumb()
        scale = self._view_scale
        if live is None or scale is None:
            return None
        found = subpixel(route["snap"], live, dx, dy)
        if found is None:
            return None
        rest = (-found[0] / scale[0], -found[1] / scale[1])
        self._log_move(f"  fine rest ({rest[0]:+.2f}, {rest[1]:+.2f}) steps")
        return rest

    @staticmethod
    def _tweak(rest: tuple[float, float] | None) -> tuple[int, int] | None:
        """Whole steps for what is left, or None when under SUB_STEP."""
        if rest is None:
            return None
        step = tuple(
            0 if abs(part) < SUB_STEP else max(-SUB_MAX, min(SUB_MAX, round(part)))
            for part in rest
        )
        return None if step == (0, 0) else (step[0], step[1])

    @staticmethod
    def _sweep_scale(
        shifts: list[int], size: int, edge: int | None = None
    ) -> float | None:
        """Picture shift per step, from the full steps of a sweep."""
        # The last two can be the part-step and the stop: leave them out
        # when there are enough others.
        full = shifts[:-1] if len(shifts) >= 3 else shifts[:1]
        if edge is not None:
            # A shift at the search's edge says "this far or more", not
            # how far: a scale from it comes out too small (#171).
            full = [n for n in full if abs(n) < edge]
        if len(full) < 1:
            return None
        ordered = sorted(full)
        middle = ordered[len(ordered) // 2]
        # Steps of the other sign, or far from the middle, are wrong
        # matches: leave them out.
        agree = [
            n for n in full if n * middle > 0 and abs(n - middle) <= abs(middle) / 2
        ]
        if not agree:
            return None
        agree.sort()
        return agree[len(agree) // 2] / size

    def _now(self) -> float:
        return time.monotonic()

    def _log_move(self, text: str, fresh: bool = False) -> None:
        """One line per move event, so a real run can be read back."""
        path = Path(self.config_file).parent / MOVE_LOG
        try:
            if fresh and path.is_file() and path.stat().st_size > MOVE_LOG_BYTES:
                path.unlink()
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
        except OSError:
            return

    def _live(self) -> bool:
        return self._now() - self._frame_at < FRAME_FRESH_S

    def _apply_patrol(self) -> None:
        """Patrol runs on this PC: Go to each stored position in turn.

        The camera's own patrol uses its own points, which this camera
        keeps at x 0, y 0, so it never moves (#128).
        """
        if self._hold:
            return
        self._stop_patrol()
        if not self.patrol.get():
            self.status.set("Patrol off")
            return
        if self.session is None:
            self.patrol.set(False)
            self.status.set("Connect first")
            return
        session = self.session
        stored = sorted(self._spots)
        if len(stored) < 2:
            self.patrol.set(False)
            self.status.set("Patrol needs two or more stored positions")
            return
        self._patrol_session = session
        self._patrol_next = min(stored)
        self._patrol_step(self._patrol_gen)

    def _patrol_step(self, gen: int) -> None:
        # A step for an older tick of the box: the read below lets Tk
        # run, so an untick and tick can start a second chain (#130).
        if gen != self._patrol_gen:
            return
        self._patrol_job = None
        session = self._patrol_session
        if not self.patrol.get() or session is None or self.session is not session:
            self.patrol.set(False)
            return
        stored = sorted(self._spots)
        if not stored:
            self.patrol.set(False)
            return
        # The next stored slot at or after the planned one, else the first.
        slot = next((n for n in stored if n >= self._patrol_next), stored[0])
        self._patrol_next = slot + 1

        def arrived() -> None:
            # The stay starts when the camera is there, not when it set off.
            if gen == self._patrol_gen and self.patrol.get() and self.session is session:
                self._patrol_job = self.root.after(
                    PATROL_DWELL_MS, lambda: self._patrol_step(gen)
                )

        self.go_position(slot, done=arrived)

    def _stop_patrol(self) -> None:
        if self._patrol_session is not None:
            # Patrol's Go on its way stops with it.
            self._route_cancel()
        self._patrol_gen += 1
        job = self._patrol_job
        self._patrol_job = None
        self._patrol_session = None
        if job is not None:
            with contextlib.suppress(tk.TclError):
                self.root.after_cancel(job)

    def _load_positions(self) -> None:
        # Patrol is a Checkbutton command, so setting the box sends
        # nothing. A new camera starts with no patrol from this PC, and
        # where it points is not known until the corner is found.
        self._stop_patrol()
        self.patrol.set(False)
        self._route_cancel()
        self._lose_aim()
        # Presses for the camera before belong to it (#194 review).
        self._hand_drop()
        self._free_at = 0.0
        self._free_fast = 0.0
        self._anchored = None

    def _show(self, data: bytes) -> None:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as source:
            image = source.convert("RGB")
        self._jpeg = data
        self._motion_box = None
        self._present(image)

    def _present(self, image: "Image.Image") -> None:
        # What is shown now is newer than a frame still waiting (#245).
        self._even_drop()
        self._even_at = self._now()
        self._source = image
        if self.brighten.get():
            # The screen and the browser only: motion, snapshots and the
            # copies keep the camera's own picture (#201).
            image = self._brightener.apply(image, time.monotonic())
        self._picture = image
        self._draw()
        self._note_browser(image)

    def _present_even(self, image: "Image.Image", rate: float) -> None:
        """Show a frame one frame interval after the last one shown (#245)."""
        # A frame still waiting is shown now: none waits behind another.
        self._even_flush()
        now = self._now()
        due = now
        if self._even_at is not None:
            due = self._even_at + 1.0 / max(rate, EVEN_SLOWEST_FPS)
        if due - now <= EVEN_NOW_S:
            self._present(image)
            return
        self._even_picture = image
        self._even_job = self.root.after(
            max(1, round((due - now) * 1000)), lambda: self._even_flush(due)
        )

    def _even_flush(self, due: float | None = None) -> None:
        """Show the frame waiting to be shown evenly, if one waits."""
        if self._even_picture is not None:
            self._present(self._even_picture)
            if due is not None and self._even_at is not None:
                # A timer that fires late does not push the frames after
                # it later: they keep the stream's own pace.
                self._even_at = min(self._even_at, due)

    def _even_drop(self) -> None:
        if self._even_job is not None:
            self.root.after_cancel(self._even_job)
        self._even_job = None
        self._even_picture = None

    def _note_browser(self, image: "Image.Image") -> None:
        now = time.monotonic()
        if now - self._web_at < 0.2:
            return
        self._web_at = now
        # The image itself, not a copy of its 2.7 MB of bytes: nothing
        # changes a frame's image after it is made, and only a browser
        # asking for a picture pays for the JPEG (#197).
        with self._frame_lock:
            self._web_seq += 1
            self._web_raw = image

    def _on_stage(self, event: tk.Event) -> None:
        if event.widget is not self.stage or self._picture is None:
            return
        if (event.width, event.height) == self._drawn:
            return
        self._draw()

    def _box(self) -> tuple[int, int]:
        width = self.stage.winfo_width()
        height = self.stage.winfo_height()
        if width < 100 or height < 100:
            return STAGE_W, STAGE_H
        return width, height

    def _draw(self) -> None:
        from PIL import Image, ImageTk

        if self._picture is None:
            return
        width, height = self._box()
        source_w, source_h = self._picture.size
        crop = (0, 0, source_w, source_h)
        # The picture fits the stage, larger or smaller than the camera
        # size, so Picture only and full screen fill the screen. A zoomed
        # view has that same size, so "2x" is exactly twice the 1x view.
        # Bilinear is the preview. The saved file keeps the camera
        # picture. At a whole factor of 2 or more, nearest is pixel
        # doubling: the same look at less cost (#113).
        base = min(width / source_w, height / source_h)
        size = (max(1, int(source_w * base)), max(1, int(source_h * base)))
        upscale = base * self._zoom
        # Larger than the camera's picture: bicubic keeps edges sharper
        # than bilinear, for about 5 ms more a frame at 1.7 times (#201).
        if pixel_doubling(upscale):
            method = Image.NEAREST
        elif upscale > 1:
            method = Image.BICUBIC
        else:
            method = Image.BILINEAR
        if self._zoom > 1:
            crop = zoom_box(
                source_w, source_h, self._zoom, *self._focus
            )
            frame = self._picture.crop(crop).resize(size, method)
        elif size == self._picture.size:
            frame = self._picture
        else:
            frame = self._picture.resize(size, method, reducing_gap=2.0)
        self._shown_frame = frame
        self._draw_count += 1
        center_x = max(self.stage.winfo_width(), 1) // 2
        center_y = max(self.stage.winfo_height(), 1) // 2
        # Shown pixels per thumbnail pixel, for the lead (#211).
        self._lead_scale = (
            source_w / THUMB[0] * frame.width / (crop[2] - crop[0]),
            source_h / THUMB[1] * frame.height / (crop[3] - crop[1]),
        )
        self._placed = (
            center_x - frame.width // 2,
            center_y - frame.height // 2,
            frame.width,
            frame.height,
            crop,
        )
        # One Tk image and one canvas item, the new frame pasted in: a new
        # image and item for every frame cost most of the frame (#197).
        photo = self._photo
        if photo is None or (photo.width(), photo.height()) != frame.size:
            self._photo = ImageTk.PhotoImage(frame)
            self.stage.delete("picture")
            self.stage.create_image(
                center_x,
                center_y,
                image=self._photo,
                anchor="center",
                tags="picture",
            )
            self.stage.tag_lower("picture")
            # The strips beside a moved picture stay under it (#288).
            self.stage.tag_lower("fill")
        else:
            photo.paste(frame)
        self._lead_place()
        # The motion box is drawn again over it.
        self.stage.delete("pic")
        if not self._lead.active():
            # While a lead moves the picture, a box drawn where the
            # camera's picture is would sit beside what moved (#212 review).
            self._draw_motion(frame.size, center_x, center_y, crop)
        self._refresh_position()
        self._draw_zones()
        self._drawn = (self.stage.winfo_width(), self.stage.winfo_height())

    def _zone_under(self, x: int, y: int) -> tuple[int, int] | None:
        placed = self._placed
        picture = self._picture
        if placed is None or picture is None:
            return None
        left, top, shown_w, shown_h, crop = placed
        if not (left <= x < left + shown_w and top <= y < top + shown_h):
            return None
        source_w, source_h = picture.size
        picture_x = crop[0] + (x - left) * (crop[2] - crop[0]) / shown_w
        picture_y = crop[1] + (y - top) * (crop[3] - crop[1]) / shown_h
        return zone_at(int(picture_x), int(picture_y), source_w, source_h)

    def _zone_press(self, event: tk.Event) -> str | None:
        self.stage.focus_set()
        if not self.edit_zones.get():
            # Zone editing paints with the left button; otherwise a
            # zoomed picture moves with it (#150).
            if self._zoom > 1 and self._placed is not None:
                # The center of the view as shown: a wheel zoom near an
                # edge leaves _focus outside what the view can reach,
                # and a drag back would first have to undo that.
                crop = self._placed[4]
                width, height = self._picture.size if self._picture else (1, 1)
                self._pan_from = (
                    event.x,
                    event.y,
                    (crop[0] + crop[2]) / 2 / max(width, 1),
                    (crop[1] + crop[3]) / 2 / max(height, 1),
                )
                self.stage.configure(cursor="fleur")
                return "break"
            return None
        zone = self._zone_under(event.x, event.y)
        if zone is None:
            self._zone_paint = None
            return "break"
        # The first zone decides: a drag that starts on a mark clears.
        self._zone_paint = zone not in self._motion.ignore
        self._zone_last = zone
        self._set_zones([zone])
        return "break"

    def _zone_drag(self, event: tk.Event) -> str | None:
        if self._pan_from is not None:
            self._pan(event.x, event.y)
            return "break"
        if not self.edit_zones.get() or self._zone_paint is None:
            return None
        zone = self._zone_under(event.x, event.y)
        if zone is None:
            # Off the picture: a drag that comes back starts a new line,
            # not one across zones the pointer never crossed.
            self._zone_last = None
            return "break"
        if self._zone_last is None:
            self._zone_last = zone
        # A quick drag skips zones between two events: fill the line.
        (c0, r0), (c1, r1) = self._zone_last, zone
        steps = max(abs(c1 - c0), abs(r1 - r0), 1)
        self._set_zones(
            [
                (
                    c0 + round((c1 - c0) * step / steps),
                    r0 + round((r1 - r0) * step / steps),
                )
                for step in range(1, steps + 1)
            ]
        )
        self._zone_last = zone
        return "break"

    def _end_pan(self, _event: object = None) -> None:
        """Forget a drag: its release may never come (focus lost), or
        the zoom changed under it."""
        if self._pan_from is not None:
            self._pan_from = None
            self.stage.configure(cursor="")

    def _pan(self, x: int, y: int) -> None:
        """Move the zoomed view with the pointer, inside the picture."""
        placed = self._placed
        picture = self._picture
        if self._pan_from is None or placed is None or picture is None:
            return
        start_x, start_y, fx, fy = self._pan_from
        _left, _top, shown_w, shown_h, crop = placed
        source_w, source_h = picture.size
        # Screen pixels to picture fractions: the picture follows the
        # pointer, so the view's center moves the other way.
        fx -= (x - start_x) * (crop[2] - crop[0]) / max(shown_w, 1) / source_w
        fy -= (y - start_y) * (crop[3] - crop[1]) / max(shown_h, 1) / source_h
        # Keep the center where the view still fits. At an edge the drag
        # starts again from here, so a drag back moves at once instead of
        # first undoing the drag past the edge (#152 review).
        half_w = (crop[2] - crop[0]) / source_w / 2
        half_h = (crop[3] - crop[1]) / source_h / 2
        kept = (
            min(max(fx, half_w), 1 - half_w),
            min(max(fy, half_h), 1 - half_h),
        )
        if kept != (fx, fy):
            start_x, start_y, *_ = self._pan_from
            self._pan_from = (
                x if kept[0] != fx else start_x,
                y if kept[1] != fy else start_y,
                kept[0] if kept[0] != fx else self._pan_from[2],
                kept[1] if kept[1] != fy else self._pan_from[3],
            )
        self._focus = kept
        self._draw()

    def _zone_release(self, _event: object = None) -> str | None:
        if self._pan_from is not None:
            self._pan_from = None
            self.stage.configure(cursor="")
            return "break"
        if self._zone_paint is None:
            return None
        self._zone_paint = None
        self._save_zones()
        return "break"

    def _set_zones(self, zones: list[tuple[int, int]]) -> None:
        if self._zone_paint:
            changed = self._motion.ignore | frozenset(zones)
        else:
            changed = self._motion.ignore - frozenset(zones)
        if changed != self._motion.ignore:
            self._motion.ignore = changed
            self._draw_zones()

    def _zones_clear(self, event: tk.Event) -> str | None:
        if not self.edit_zones.get() or isinstance(
            event.widget, TYPING_WIDGETS
        ):
            return None
        self._motion.ignore = frozenset()
        self._draw_zones()
        self._save_zones()
        self.status.set("Zones cleared")
        return "break"

    def _apply_zone_edit(self) -> None:
        self._zone_paint = None
        # The zones are drawn where the camera's picture is (#212 review).
        self._lead_stop()
        if self.edit_zones.get():
            self.status.set(ZONE_HINT)
        elif self.status.get() == ZONE_HINT:
            self.status.set("")
        self._draw_zones()

    def _save_zones(self) -> None:
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                zones=self._motion.ignore,
            )
        except (OSError, ValueError) as exc:
            self.status.set(_status_text(exc))

    def _draw_zones(self) -> None:
        """Shade the ignored zones while they are edited."""
        self.stage.delete("zones")
        placed = self._placed
        picture = self._picture
        ignore = self._motion.ignore
        if not self.edit_zones.get() or placed is None or picture is None:
            return
        left, top, shown_w, shown_h, crop = placed
        source_w, source_h = picture.size
        scale_x = shown_w / max(crop[2] - crop[0], 1)
        scale_y = shown_h / max(crop[3] - crop[1], 1)

        def place(value: float, start: int, origin: int, span: int, scale: float) -> int:
            spot = origin + int((value - start) * scale)
            return min(max(spot, origin), origin + span)

        # A faint grid shows where the zones are before any is marked.
        for column in range(1, ZONE_COLUMNS):
            x = place(column * source_w / ZONE_COLUMNS, crop[0], left, shown_w, scale_x)
            if left < x < left + shown_w:
                self.stage.create_line(
                    x, top, x, top + shown_h, fill="#9aa4b2", dash=(1, 3), tags="zones"
                )
        for row in range(1, ZONE_ROWS):
            y = place(row * source_h / ZONE_ROWS, crop[1], top, shown_h, scale_y)
            if top < y < top + shown_h:
                self.stage.create_line(
                    left, y, left + shown_w, y, fill="#9aa4b2", dash=(1, 3), tags="zones"
                )
        for row in range(ZONE_ROWS):
            y0 = place(row * source_h / ZONE_ROWS, crop[1], top, shown_h, scale_y)
            y1 = place(
                (row + 1) * source_h / ZONE_ROWS, crop[1], top, shown_h, scale_y
            )
            column = 0
            while column < ZONE_COLUMNS:
                if (column, row) not in ignore:
                    column += 1
                    continue
                # One rectangle per run of marked zones in a row.
                start = column
                while column < ZONE_COLUMNS and (column, row) in ignore:
                    column += 1
                x0 = place(
                    start * source_w / ZONE_COLUMNS, crop[0], left, shown_w, scale_x
                )
                x1 = place(
                    column * source_w / ZONE_COLUMNS, crop[0], left, shown_w, scale_x
                )
                if x1 > x0 and y1 > y0:
                    self.stage.create_rectangle(
                        x0,
                        y0,
                        x1,
                        y1,
                        fill="#3b6fd8",
                        stipple="gray25",
                        outline="",
                        tags="zones",
                    )

    def _wheel(self, event: tk.Event) -> str:
        placed = self._placed
        picture = self._picture
        if placed is None or picture is None or event.delta == 0:
            return "break"
        left, top, shown_w, shown_h, crop = placed
        # The point under the cursor becomes the center of the new view.
        # A point beside the picture is fine: zoom_box keeps the view in.
        inside_x = (event.x - left) / max(shown_w, 1)
        inside_y = (event.y - top) / max(shown_h, 1)
        source_w, source_h = picture.size
        self._focus = (
            (crop[0] + inside_x * (crop[2] - crop[0])) / source_w,
            (crop[1] + inside_y * (crop[3] - crop[1])) / source_h,
        )
        self._end_pan()
        self._zoom = next_zoom(self._zoom, event.delta > 0)
        if self._zoom == 1:
            self._focus = (0.5, 0.5)
        self.status.set(
            f"Zoom {self._zoom:g}x. Drag to move, right-click for the whole picture."
        )
        self._draw()
        return "break"

    def _zoom_reset(self, _event: object = None) -> str:
        self._end_pan()
        self._zoom = 1.0
        self._focus = (0.5, 0.5)
        self._draw()
        self.status.set("Zoom 1x, the whole picture")
        return "break"

    def _draw_motion(
        self,
        shown: tuple[int, int],
        center_x: int,
        center_y: int,
        crop: tuple[int, int, int, int] | None = None,
    ) -> None:
        box = self._motion_box
        source_w, source_h = self._frame_size
        if box is None or source_w < 1 or source_h < 1:
            return
        if crop is None:
            crop = (0, 0, source_w, source_h)
        # The box and the crop are both in picture pixels: a box is only
        # set for decoded frames, which are the picture.
        scale = shown[0] / max(crop[2] - crop[0], 1)
        left = center_x - shown[0] // 2
        top = center_y - shown[1] // 2

        def place(value: int, start: int, origin: int, span: int) -> int:
            # Clipped to the picture: a box partly outside a zoomed view
            # must not draw in the empty bars beside it.
            spot = origin + int((value - start) * scale)
            return min(max(spot, origin), origin + span)

        x0, y0, x1, y1 = box
        if x1 <= crop[0] or x0 >= crop[2] or y1 <= crop[1] or y0 >= crop[3]:
            # The motion is outside the zoomed part: nothing to mark.
            return
        self.stage.create_rectangle(
            place(x0, crop[0], left, shown[0]),
            place(y0, crop[1], top, shown[1]),
            place(x1, crop[0], left, shown[0]),
            place(y1, crop[1], top, shown[1]),
            outline="#e07a1f",
            width=2,
            tags="pic",
        )

    def _remember(self) -> str:
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
            )
        except (OSError, ValueError) as exc:
            return _status_text(exc)
        return ""

    def _window_later(self, event: tk.Event) -> None:
        if event.widget is not self.root:
            return
        if self._window_job is not None:
            self.root.after_cancel(self._window_job)
        self._window_job = self.root.after(800, self._store_window)

    def _drop_window_timer(self, event: tk.Event) -> None:
        if event.widget is not self.root:
            return
        self._cancel_window_timer()

    def _cancel_window_timer(self) -> None:
        job = self._window_job
        self._window_job = None
        if job is None:
            return
        try:
            self.root.after_cancel(job)
        except tk.TclError:
            return

    def _set_title(self, text: str) -> None:
        self._title = text
        marker = f"Motion {self._last_motion} - " if self._last_motion else ""
        self.root.title(marker + text)

    def _on_motion(self) -> None:
        self._last_motion = time.strftime("%H:%M:%S")
        self._set_title(self._title)
        with contextlib.suppress(tk.TclError):
            self.root.bell()

    def _apply_brighten(self) -> None:
        self._brightener = Brightener()
        if self._source is not None:
            # A still picture (a snapshot) shows the change at once.
            self._present(self._source)
        if not self._save_setting(bright=bool(self.brighten.get())):
            return
        self.status.set(
            "Dark pictures are brightened on screen" if self.brighten.get()
            else "The picture is shown as the camera sends it"
        )

    def _apply_alert(self) -> None:
        if not self.motion_alert.get():
            self._last_motion = ""
            self._alert = MotionAlert()
            self._set_title(self._title)
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                alert=bool(self.motion_alert.get()),
            )
        except (OSError, ValueError) as exc:
            self.status.set(f"Motion alert not saved: {_status_text(exc)}")
            return
        self.status.set("Motion alert on" if self.motion_alert.get() else "Motion alert off")

    def _show_panels(self) -> None:
        hide = bool(self.picture_only.get())
        for panel in self._panels:
            if hide:
                panel.grid_remove()
            else:
                panel.grid()
        if hide:
            # Keys must not go on into a hidden field: typing would edit
            # the camera address unseen, and Return would Connect.
            self.stage.focus_set()

    def _apply_view(self) -> None:
        self._show_panels()
        self._save_setting(only_picture=bool(self.picture_only.get()))

    def _toggle_view(self, _event: object = None) -> str:
        if self.edit_zones.get():
            # Tk sends a quick second press here only: it is a zone press,
            # not a view change.
            if _event is None:
                return "break"
            return self._zone_press(_event) or "break"
        self.picture_only.set(not self.picture_only.get())
        self._apply_view()
        return "break"

    def _set_fullscreen(self, on: bool) -> None:
        self._fullscreen = on
        try:
            self.root.attributes("-fullscreen", on)
        except tk.TclError:
            self._fullscreen = False

    def _toggle_fullscreen(self, _event: object = None) -> str:
        self._set_fullscreen(not self._fullscreen)
        return "break"

    def _leave_views(self, _event: object = None) -> None:
        if self._fullscreen:
            self._set_fullscreen(False)
        if self.picture_only.get():
            self.picture_only.set(False)
            self._apply_view()

    def _store_window(self) -> None:
        self._window_job = None
        if self._fullscreen:
            # Full screen is not the size to open with next time.
            return
        size = window_size(
            {
                "window_width": self.root.winfo_width(),
                "window_height": self.root.winfo_height(),
            }
        )
        if size is None:
            return
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                width=size[0],
                height=size[1],
            )
        except (OSError, ValueError):
            return

    def _close(self) -> None:
        self._hold_stop()
        self._stop_patrol()
        self._route_cancel()
        self._ping_gen += 1
        closing = getattr(self, "_closing", None)
        if closing is not None:
            closing.set()
        browser = getattr(self, "_browser", None)
        if browser is not None:
            threading.Thread(
                target=browser.shutdown, name="mipc-web-stop", daemon=True
            ).start()
        footage = getattr(self, "_footage", None)
        if footage is not None:
            try:
                exists = bool(footage.window.winfo_exists())
            except tk.TclError:
                exists = False
            if exists:
                with contextlib.suppress(tk.TclError):
                    footage.close()
        self._stop_watch()
        self._stop_copy()
        self._cancel_window_timer()
        self._store_window()
        self.root.destroy()

    def _start_ping(self) -> None:
        self._ping_gen += 1
        gen = self._ping_gen
        session = self.session
        thread = threading.Thread(
            target=self._ping_loop,
            args=(gen, session.host, session),
            name="mipc-ping",
            daemon=True,
        )
        thread.start()

    def _ping_loop(self, gen: int, host: str, session: object = None) -> None:
        while gen == self._ping_gen:
            try:
                ms = ping_once(host)
            except Exception:
                ms = None
            if gen != self._ping_gen:
                return
            self._ping_ms = ms
            self._ping_known = True
            if session is not None:
                self._keep_awake(session)
            time.sleep(2)

    def _keep_awake(self, session: object) -> None:
        """A small read when the camera has had no request for
        KEEP_AWAKE_S, so the next press is answered at once (#252). Never
        while another request holds the camera, and never on the window's
        thread."""
        if session is not self.session or time.monotonic() - self._asked_at < KEEP_AWAKE_S:
            return
        if not self._camera.acquire(blocking=False):
            return
        try:
            self._asked_at = time.monotonic()
            session.keep_awake()
        except Exception:
            # The next real request says what is wrong, where it matters.
            pass
        finally:
            self._camera.release()

    def _toggle_watch(self) -> None:
        if self.watch.get():
            if self.session is None:
                self.watch.set(False)
                self.status.set("Connect first")
                return
            self._start_watch()
            return
        self._stop_watch()
        self._sync_copy()
        self.status.set("Watch off")

    def _start_watch(self) -> None:
        if self._card:
            return
        self._stop_copy()
        self._stop_watch()
        self._watch_stop.clear()
        self._watch_gen += 1
        gen = self._watch_gen
        self._pace.reset()
        thread = threading.Thread(
            target=self._watch_loop,
            args=(gen,),
            name="mipc-watch",
            daemon=True,
        )
        self._watch_thread = thread
        thread.start()

    def _watch_loop(self, gen: int) -> None:
        from mipc_local.play import find_ffmpeg

        if find_ffmpeg() is None:
            self._jpeg_loop(gen, "ffmpeg is not on PATH")
            return
        copy_failed = False
        while gen == self._watch_gen and not self._watch_stop.is_set():
            if self._wait_for_stream(gen):
                return
            if gen != self._watch_gen or self._watch_stop.is_set():
                return
            asked = bool(self.copy_pc.get())
            copying = use_copy(asked, copy_failed)
            self._stream_went_live = False
            if self._stream_loop(gen, copying):
                return
            if gen != self._watch_gen or self._watch_stop.is_set():
                return
            # Only a copy that never showed a picture counts as failed.
            # A stream that ran and then dropped copies again next time.
            copy_failed = copying and not self._stream_went_live
            self._hold_stream()
            self._one_snapshot(gen)

    def _hold_stream(self) -> None:
        self._stream_free_at = time.monotonic() + STREAM_HOLD_S

    def _wait_for_stream(self, gen: int) -> bool:
        while time.monotonic() < self._stream_free_at:
            if gen != self._watch_gen or self._watch_stop.is_set():
                return True
            self._one_snapshot(gen)
            remain = self._stream_free_at - time.monotonic()
            if remain <= 0:
                break
            if self._watch_stop.wait(min(1.0, remain)):
                return True
        return gen != self._watch_gen or self._watch_stop.is_set()

    def _one_snapshot(self, gen: int) -> None:
        try:
            with self._camera:
                if gen != self._watch_gen or self.session is None:
                    return
                data = self.session.snapshot()
        except Exception as exc:
            self.root.after(
                0, lambda e=exc, g=gen: self._watch_error(e, g)
            )
            return
        self.root.after(0, lambda d=data, g=gen: self._retry_frame(d, g))

    def _retry_frame(self, data: bytes, gen: int) -> None:
        if gen != self._watch_gen:
            return
        self._show(data)
        reason = getattr(self, "_stream_reason", "")
        self._watch_say(f"Reconnecting stream ({reason})" if reason else "Reconnecting stream")

    def _jpeg_loop(self, gen: int, note: str | None = None) -> None:
        while gen == self._watch_gen:
            failed = False
            try:
                with self._camera:
                    if gen != self._watch_gen or self.session is None:
                        return
                    data = self.session.snapshot()
            except Exception as exc:
                failed = True
                self.root.after(
                    0, lambda e=exc, g=gen: self._watch_error(e, g)
                )
            else:
                self.root.after(
                    0,
                    lambda d=data, g=gen, n=note: self._watch_frame(
                        d, g, n
                    ),
                )
            if self._watch_stop.wait(watch_wait(failed)):
                return

    def _stream_loop(self, gen: int, copying: bool) -> bool:
        from mipc_local.play import find_ffmpeg

        # Each attempt gives its own reason, or none.
        self._stream_reason = ""
        ffmpeg = find_ffmpeg()
        if ffmpeg is None or self.session is None:
            return False
        if gen != self._watch_gen or self._watch_stop.is_set():
            return True
        try:
            # Tk first: the window thread may be waiting for this lock.
            token = _picture_token(self.picture.get())
            with self._camera:
                if gen != self._watch_gen or self.session is None:
                    return True
                url = self.session.stream_url(token)
        except Exception as exc:
            self._stream_reason = _status_text(exc)
            return False
        return self._decode_stream(gen, ffmpeg, url, copying)

    def _decode_stream(
        self,
        gen: int,
        ffmpeg: str,
        url: str,
        copying: bool,
    ) -> bool:
        from mipc_local.archive import (
            copy_env,
            copy_pipe_command,
            decode_pipe_command,
            prepare_folder,
            prune,
            segment_pattern,
            segment_seconds,
        )
        from mipc_local.play import (
            START_TIMEOUT_S,
            decode_command,
            drain,
            frame_bytes,
            next_frame,
            open_player,
            stop_player,
            terminate_player,
            watch_stderr,
        )

        decode = None
        try:
            if copying:
                folder = prepare_folder(self._footage_path())
                prune(folder)
                seconds = segment_seconds(self._minutes())
                player = open_player(
                    copy_pipe_command(
                        ffmpeg, url, segment_pattern(folder), seconds
                    ),
                    env=copy_env(),
                )
            else:
                player = open_player(decode_command(ffmpeg, url))
        except (OSError, ValueError):
            return False
        if gen != self._watch_gen or self._watch_stop.is_set():
            stop_player(player)
            return True
        if player.stdout is None or player.stderr is None:
            stop_player(player)
            return False
        if copying:
            threading.Thread(
                target=drain,
                args=(player.stderr,),
                name="mipc-copy",
                daemon=True,
            ).start()
            try:
                decode = open_player(
                    decode_pipe_command(ffmpeg), stdin=player.stdout
                )
            except OSError:
                stop_player(player)
                return False
            source = decode
        else:
            source = player
        if source.stdout is None or source.stderr is None:
            stop_player(player)
            if decode is not None:
                stop_player(decode)
            return False
        found: dict[str, tuple[int, int]] = {}
        threading.Thread(
            target=watch_stderr,
            args=(source.stderr, found),
            name="mipc-stream",
            daemon=True,
        ).start()

        def give_up() -> None:
            if "size" not in found:
                self._stream_reason = (
                    f"no picture from the camera in {START_TIMEOUT_S} s"
                )
                terminate_player(source)
                if source is not player:
                    terminate_player(player)

        timer = threading.Timer(START_TIMEOUT_S, give_up)
        timer.daemon = True
        timer.start()
        pending = bytearray()
        try:
            if gen != self._watch_gen or self._watch_stop.is_set():
                return True
            self._player = player
            self._decode = decode
            while "size" not in found:
                if gen != self._watch_gen or self._watch_stop.is_set():
                    return True
                chunk = source.stdout.read(65536)
                if not chunk:
                    return False
                pending.extend(chunk)
            timer.cancel()
            if gen != self._watch_gen or self._watch_stop.is_set():
                return True
            width, height = found["size"]
            self._copy_live = copying
            self._stream_went_live = True
            self._stream_reason = ""
            needed = frame_bytes(width, height)
            while gen == self._watch_gen and not self._watch_stop.is_set():
                payload = next_frame(pending, source.stdout, needed)
                if payload is None:
                    return False
                live, average = self._pace.add(time.perf_counter())
                self._offer_frame(
                    payload, width, height, gen, live, average
                )
            return True
        finally:
            timer.cancel()
            if self._player is player:
                self._player = None
            if self._decode is decode:
                self._decode = None
            if decode is not None:
                stop_player(decode)
            stop_player(player)

    def _offer_frame(
        self,
        payload: bytes,
        width: int,
        height: int,
        gen: int,
        live: float,
        average: float,
    ) -> None:
        with self._frame_lock:
            self._latest = (payload, width, height, live, average)
            due = self._paint_due
            self._paint_due = True
        if not due:
            self.root.after(0, lambda g=gen: self._paint_latest(g))

    def _paint_latest(self, gen: int) -> None:
        with self._frame_lock:
            item = self._latest
            self._latest = None
            self._paint_due = False
        if item is None or gen != self._watch_gen:
            return
        payload, width, height, live, average = item
        try:
            self._show_rgb(payload, width, height, average)
        except Exception as exc:
            self.status.set(_status_text(exc))
            return
        paused = bool(self.copy_pc.get() and not self._copy_live)
        self._watch_say(
            watch_status(
                live,
                average,
                self._ping_ms,
                paused,
                self._ping_known,
                self._motion_pct,
                self._last_motion,
                self._zoom,
                editing=bool(self.edit_zones.get()),
                zones=len(self._motion.ignore),
            )
        )
        with self._frame_lock:
            pending = self._latest is not None
            if pending:
                self._paint_due = True
        if pending and gen == self._watch_gen:
            self.root.after(0, lambda g=gen: self._paint_latest(g))

    def _status_written(self, *_args: object) -> None:
        self._said_at = time.monotonic()

    def _watch_say(self, text: str) -> None:
        """Show the Watch line unless another message is still fresh."""
        if self._route is not None:
            # A move's progress keeps the line until the move ends.
            return
        current = self.status.get()
        # A blank line holds no message.
        if current and current != self._watch_said and (
            time.monotonic() - self._said_at < NOTICE_S
        ):
            return
        self._watch_said = text
        self.status.set(text)

    def _show_rgb(
        self, data: bytes, width: int, height: int, rate: float = 0.0
    ) -> None:
        """Take one frame of the stream. ``rate``: the stream's frames per
        second, to show frames evenly by (#245); 0 shows this one now."""
        from PIL import Image

        self._frame_at = time.monotonic()
        self._last_frame = (data, width, height)
        # One image of the frame for the meter and the window (#197).
        picture = Image.frombytes("RGB", (width, height), data)
        self._switch_tick(data, width, height, self._frame_at)
        self._night_tick(data, width, height)
        self._motion_pct = self._motion.read(
            data, time.monotonic(), width, height, picture
        )
        if self._route is not None:
            self._route_pct = self._route_meter.read(
                data, time.monotonic(), width, height
            )
        turn = self._route.get("turn") if self._route is not None else None
        small = (
            lead_thumb(data, width, height)
            if turn is not None or self._lead.leading()
            else None
        )
        if turn is not None:
            # The move's own time, stop to stop, frame to frame (#280).
            turn.feed(small, self._now())
        shown = True
        if self._lead.leading():
            # How far the camera's own picture shows the pressed turn. A
            # picture still turning is not shown: the last still one stays,
            # where the lead puts it (#237).
            shown = self._lead.look(small, self._now())
        self._motion_box = self._motion.box
        now = time.monotonic()
        self._motion_log.feed(
            self._motion_pct,
            time.time(),
            # The camera's own turn, or a night switch, is not motion
            # in the room.
            quiet=(
                self._route is not None
                or self._nudging
                or now < self._turned_until
                or now < self._night_quiet_until
                or self._night_busy
                or self._calibrating is not None
            ),
        )
        if (
            self.motion_alert.get()
            and time.monotonic() >= self._night_quiet_until
            and self._alert.check(self._motion_pct, time.monotonic())
        ):
            self._on_motion()
        self._frame_size = (width, height)
        if shown:
            self._held = None
            if rate > 0 and not self._lead.leading():
                self._present_even(picture, rate)
            else:
                # The lead places each picture as it comes (#211).
                self._present(picture)
            if (
                self._view_scale is not None
                and not self._lead.active()
                and self._route is None
                and self._now() >= max(self._room_due, self._free_at + ROOM_SETTLE_S)
            ):
                self._room_keep(data, width, height, picture)
        else:
            self._held = picture
            # The browser has no lead to place a picture by: it gets the
            # camera's own, as before.
            browse = picture
            if self.brighten.get():
                browse = self._brightener.apply(picture, time.monotonic())
            self._note_browser(browse)

    def _watch_error(self, exc: BaseException, gen: int) -> None:
        if gen != self._watch_gen:
            return
        self.status.set(_status_text(exc))

    def _watch_frame(
        self, data: bytes, gen: int, note: str | None = None
    ) -> None:
        if gen != self._watch_gen:
            return
        self._show(data)
        if note:
            self.status.set(note)
            return
        live, average = self._pace.add(time.perf_counter())
        paused = bool(self.copy_pc.get() and not self._copy_live)
        self._watch_say(
            watch_status(
                live,
                average,
                self._ping_ms,
                paused,
                self._ping_known,
                last_motion=self._last_motion,
                zoom=self._zoom,
                editing=bool(self.edit_zones.get()),
                zones=len(self._motion.ignore),
            )
        )

    def _stop_watch(self) -> None:
        from mipc_local.play import terminate_player

        # Unwatched, the camera may turn: where the view lies is not known.
        self._room.clear()
        self._room_at = None
        self._room_still = False
        self._room_measured = None
        self._motion_log.flush()
        self._lead_stop()
        self._even_drop()
        self._watch_gen += 1
        self._watch_stop.set()
        player = self._player
        decode = self._decode
        thread = self._watch_thread
        self._player = None
        self._decode = None
        self._watch_thread = None
        if decode is not None:
            terminate_player(decode)
        if player is not None:
            terminate_player(player)
        if decode is not None or player is not None:
            self._hold_stream()
            return
        if thread is not None and thread.is_alive():
            self._hold_stream()


    def _minutes(self) -> int:
        text = self.segment.get().split(" ", 1)[0]
        try:
            minutes = int(text)
        except ValueError:
            minutes = 30
        return segment_choice({"segment_minutes": minutes})

    def _save_archive(self) -> bool:
        return self._save_setting(
            segment=self._minutes(), copy=bool(self.copy_pc.get())
        )

    def _apply_copy(self) -> None:
        # Items 1 and 2 of #143: a Copy or file-length change says what
        # it does, as it can stop the picture for a few seconds.
        if not self._save_archive():
            return
        copying = bool(self.copy_pc.get())
        what = (
            f"Copy to this PC on, {self._minutes()} min files"
            if copying
            else "Copy to this PC off"
        )
        if self.session is None:
            self.status.set(f"{what}: starts after Connect")
            return
        if self.watch.get():
            if self._card:
                self.status.set(f"{what}: applies when card playback ends")
                return
            self.status.set(f"{what}: restarting the picture")
            self._start_watch()
            return
        self._sync_copy()
        self.status.set(what)

    def _sync_copy(self) -> None:
        if self.watch.get():
            return
        if (
            not self.copy_pc.get()
            or self.session is None
            or not hasattr(self.session, "stream_url")
        ):
            self._stop_copy()
            return
        self._start_copy()

    def _start_copy(self) -> None:
        if self._card:
            return
        self._stop_copy()
        self._copy_stop.clear()
        self._copy_gen += 1
        gen = self._copy_gen
        thread = threading.Thread(
            target=self._copy_loop,
            args=(gen,),
            name="mipc-archive",
            daemon=True,
        )
        self._copy_thread = thread
        thread.start()

    def _stop_copy(self) -> None:
        from mipc_local.play import terminate_player

        self._copy_gen += 1
        self._copy_stop.set()
        player = self._copy_player
        thread = self._copy_thread
        self._copy_player = None
        self._copy_thread = None
        if player is not None:
            terminate_player(player)
            self._hold_stream()
            return
        if thread is not None and thread.is_alive():
            self._hold_stream()

    def _wait_for_copy(self, gen: int) -> bool:
        while time.monotonic() < self._stream_free_at:
            if (
                gen != self._copy_gen
                or self._copy_stop.is_set()
                or self.watch.get()
            ):
                return True
            remain = self._stream_free_at - time.monotonic()
            if remain <= 0:
                break
            if self._copy_stop.wait(min(1.0, remain)):
                return True
        return (
            gen != self._copy_gen
            or self._copy_stop.is_set()
            or self.watch.get()
        )

    def _copy_loop(self, gen: int) -> None:
        from mipc_local.archive import (
            copy_command,
            copy_env,
            prepare_folder,
            prune,
            segment_pattern,
            segment_seconds,
        )
        from mipc_local.play import (
            drain,
            find_ffmpeg,
            open_player,
            stop_player,
        )

        ffmpeg = find_ffmpeg()
        if ffmpeg is None or self.session is None:
            self.root.after(0, self._missing_ffmpeg)
            return
        while gen == self._copy_gen and not self._copy_stop.is_set():
            if self.watch.get() or self._wait_for_copy(gen):
                return
            player = None
            try:
                folder = prepare_folder(self._footage_path())
                prune(folder)
                seconds = segment_seconds(self._minutes())
                # Tk first: the window thread may be waiting for this lock.
                watching = bool(self.watch.get())
                token = _picture_token(self.picture.get())
                with self._camera:
                    if (
                        gen != self._copy_gen
                        or self.session is None
                        or watching
                    ):
                        return
                    url = self.session.stream_url(token)
                player = open_player(
                    copy_command(
                        ffmpeg, url, segment_pattern(folder), seconds
                    ),
                    env=copy_env(),
                )
            except Exception as exc:
                if gen != self._copy_gen or self._copy_stop.is_set():
                    return
                self._hold_stream()
                self.root.after(
                    0, lambda e=exc, g=gen: self._copy_fail(g, e)
                )
                continue
            if (
                gen != self._copy_gen
                or self._copy_stop.is_set()
                or self.watch.get()
            ):
                stop_player(player)
                return
            if player.stderr is None:
                stop_player(player)
                self._hold_stream()
                continue
            threading.Thread(
                target=drain,
                args=(player.stderr,),
                name="mipc-archive-log",
                daemon=True,
            ).start()
            self._copy_player = player
            self.root.after(0, lambda g=gen: self._copy_note(g, False))
            pruned_ok = True
            try:
                while (
                    gen == self._copy_gen and not self._copy_stop.is_set()
                ):
                    if player.poll() is not None:
                        break
                    if self._copy_stop.wait(30):
                        return
                    try:
                        prune(folder)
                    except OSError as exc:
                        # The copy goes on; the next pass tries again.
                        pruned_ok = False
                        self.root.after(
                            0, lambda e=exc, g=gen: self._copy_fail(g, e)
                        )
                    else:
                        if not pruned_ok:
                            pruned_ok = True
                            self.root.after(
                                0, lambda g=gen: self._copy_note(g, False)
                            )
            finally:
                if self._copy_player is player:
                    self._copy_player = None
                stop_player(player)
            if gen != self._copy_gen or self._copy_stop.is_set():
                return
            self._hold_stream()
            self.root.after(0, lambda g=gen: self._copy_wait(g))

    def _copy_fail(self, gen: int, exc: BaseException) -> None:
        if gen != self._copy_gen or self.watch.get():
            return
        self.status.set(_status_text(exc))

    def _copy_wait(self, gen: int) -> None:
        if gen != self._copy_gen or self.watch.get():
            return
        self.status.set("Copy waiting")

    def _missing_ffmpeg(self) -> None:
        self.status.set("ffmpeg is not on PATH")

    def _copy_note(self, gen: int, failed: bool) -> None:
        if gen != self._copy_gen or self.watch.get():
            return
        if failed:
            self.status.set("Copy stopped")
            return
        self.status.set("Copying to " + str(self._footage_path()))


    def open_browser(self) -> None:
        self._start_browser()
        self._closing = threading.Event()
        self._finalize_hold: set[tuple[str, int]] = set()
        threading.Thread(
            target=self._finalize_loop,
            name="mipc-finalize",
            daemon=True,
        ).start()

    def _start_browser(self) -> None:
        from mipc_local.web import start_browser

        lan = bool(self.browser_lan.get())
        try:
            server, urls = start_browser(
                self, "0.0.0.0" if lan else "127.0.0.1"
            )
        except OSError:
            self._browser = None
            self._set_title("MIPC local")
            self.status.set("Browser port is in use")
            return
        self._browser = server
        if not lan:
            urls = urls[:1]
        self._set_title("MIPC local  " + "  ".join(urls))

    def _stop_browser(self) -> None:
        browser = getattr(self, "_browser", None)
        self._browser = None
        if browser is None:
            return
        browser.shutdown()
        browser.server_close()

    def _apply_browser_lan(self) -> None:
        lan = bool(self.browser_lan.get())
        try:
            save_config(
                self.config_file,
                self.host.get().strip(),
                self.username.get().strip(),
                lan=lan,
            )
        except (OSError, ValueError) as exc:
            self.status.set(_status_text(exc))
        else:
            # The page restarts and every browser signs in again (#143);
            # a start failure below says its own reason.
            self.status.set(
                "Browser page open to other devices: browsers sign in again"
                if lan
                else "Browser page on this PC only: browsers sign in again"
            )
        if getattr(self, "_browser", None) is not None:
            self._end_browser_sessions()
            self._stop_browser()
        self._start_browser()

    def _end_browser_sessions(self) -> None:
        browser = getattr(self, "_browser", None)
        if browser is None:
            return
        gate = getattr(browser.RequestHandlerClass, "gate", None)
        if gate is not None:
            gate.close_all()

    def _finalize_loop(self) -> None:
        from mipc_local.archive import finalize_closed, newest_segment
        from mipc_local.play import find_ffmpeg

        closing = self._closing
        said = ""
        while not closing.is_set():
            ffmpeg = find_ffmpeg()
            if ffmpeg is not None:
                folder = self._footage_path()
                skip = None
                if self._copy_live or self._copy_player is not None:
                    skip = newest_segment(folder)
                try:
                    finalize_closed(
                        folder,
                        ffmpeg,
                        skip=skip,
                        hold=self._finalize_hold,
                    )
                except OSError as exc:
                    # A copy left unfinished is found again on the next
                    # pass; the log says why (#143), once per kind, so a
                    # lasting failure does not grow the log every 20 s.
                    # Only the kind: the text may hold a path.
                    kind = type(exc).__name__
                    if kind != said:
                        self._log_move(f"finalize failed: {kind}")
                        said = kind
                else:
                    said = ""
            if closing.wait(20):
                return

    def web_invoke(self, fn: Callable[[], object]) -> object:
        if threading.current_thread() is threading.main_thread():
            return fn()
        box: dict[str, object] = {}
        done = threading.Event()

        def run() -> None:
            try:
                box["value"] = fn()
            except BaseException as exc:
                box["error"] = exc
            done.set()

        try:
            self.root.after(0, run)
        except tk.TclError as exc:
            raise RuntimeError("The window is closed") from exc
        if not done.wait(60):
            raise TimeoutError("The window did not answer")
        error = box.get("error")
        if isinstance(error, BaseException):
            raise error
        return box.get("value")

    def web_view(self) -> dict[str, str]:
        def run() -> dict[str, str]:
            night = {"auto": "Auto", "pc": "PC", "day": "Off", "night": "On"}
            return {
                "status": self.status.get(),
                "watch": "1" if self.watch.get() else "0",
                "picture": self.picture.get(),
                "picture_help": "Smaller is the second stream.",
                "night": night.get(self.night.get(), "Auto"),
                "night_help": "Auto is the camera's sensor. PC decides from the picture.",
                "flip": "1" if self.flip.get() else "0",
                "flicker": self.flicker.get(),
                "flicker_help": (
                    "50 Hz in Europe. 60 Hz in North America."
                ),
                "mic": str(int(self.mic_level.get())),
                "mic_mute": "1" if self.mic_mute.get() else "0",
                "speaker": str(int(self.speaker_level.get())),
                "record": "1" if self.record.get() else "0",
                "brightness": str(int(self.brightness.get())),
                "contrast": str(int(self.contrast.get())),
                "color": str(int(self.saturation.get())),
                "sharpness": str(int(self.sharpness.get())),
                "day": str(int(self.motion_day.get())),
                "night_level": str(int(self.motion_night.get())),
                "track": "1" if self.motion_track.get() else "0",
                "face": "1" if self.motion_face.get() else "0",
                "alarm": "1" if self.alarm.get() else "0",
                "copy": "1" if self.copy_pc.get() else "0",
                "segment": self.segment.get(),
                "folder": self.footage_dir.get(),
                "disk": self.disk_label.get(),
                "copy_help": (
                    "Keeps 30 days. Increment splits this copy. "
                    "The card stays continuous."
                ),
                "motion_help": (
                    "Higher catches smaller motion. "
                    "Track turns toward it. "
                    "Face does not name a person. "
                    "Alarm can sound."
                ),
                "sd_help": SD_HELP,
            }

        state = self.web_invoke(run)
        if not isinstance(state, dict):
            return {}
        return {str(key): str(value) for key, value in state.items()}

    def web_login(self, host: str, username: str, password: str) -> bool:
        """Join the window's session. Never connects to a camera.

        A browser that could start a session could point this viewer at
        any address it likes, so only the window's own camera, user and
        password are accepted.
        """

        def run() -> bool:
            signed = self._signed_password
            session = self.session
            # The session's own values (an address field holding a name
            # resolves to an IP in Session.host) or the fields as typed.
            hosts = {
                str(getattr(session, "host", "") or "").strip(),
                self.host.get().strip(),
            }
            users = {
                str(getattr(session, "username", "") or "").strip(),
                self.username.get().strip(),
            }
            hosts.discard("")
            users.discard("")
            return bool(
                session is not None
                and signed
                and host.strip() in hosts
                and username.strip() in users
                and hmac.compare_digest(
                    password.encode("utf-8"), signed.encode("utf-8")
                )
            )

        return bool(self.web_invoke(run))

    def web_control(self, action: str, form: dict[str, str]) -> str:
        def run() -> str:
            self._web_action(action, form)
            return self.status.get()

        return str(self.web_invoke(run))

    def _web_percent(self, text: str) -> int | None:
        if not text.isdecimal() or not text.isascii() or int(text) > 100:
            # Item 6 of #143: say why nothing changed.
            self.status.set("Level must be a whole number from 0 to 100")
            return None
        return int(text)

    def _web_action(self, action: str, form: dict[str, str]) -> None:
        if action == "watch":
            self.watch.set(form.get("value") == "1")
            self._toggle_watch()
            return
        if action == "snapshot":
            self.snapshot()
            return
        if action == "password":
            current = form.get("current", "").encode("utf-8")
            signed = self._signed_password.encode("utf-8")
            if not signed or not hmac.compare_digest(current, signed):
                self.status.set("Type the current password")
                return
            self.new_password.set(form.get("new", ""))
            self.confirm_password.set(form.get("confirm", ""))
            self.change_password()
            return
        if action == "save":
            self._web_save()
            return
        if action == "picture":
            choice = form.get("value", "")
            if choice in ("Main 1280x720", "Smaller"):
                self.picture.set(choice)
                self._apply_picture()
            return
        if action == "nudge":
            moves = {
                "up": (0, 1),
                "down": (0, -1),
                "left": (-1, 0),
                "right": (1, 0),
                "up-left": (-1, 1),
                "up-right": (1, 1),
                "down-left": (-1, -1),
                "down-right": (1, -1),
            }
            pair = moves.get(form.get("value", ""))
            if pair is not None:
                self.step(pair[0], pair[1])
            return
        if action == "position":
            value = form.get("value", "")
            slots = {str(slot): slot for slot in range(1, POSITION_SLOTS + 1)}
            if value in slots:
                self.go_position(slots[value])
            return
        if action == "night":
            modes = {"Auto": "auto", "PC": "pc", "Off": "day", "On": "night"}
            mode = modes.get(form.get("value", ""))
            if mode is not None:
                self.night.set(mode)
                self._apply_night()
            return
        if action == "flip":
            self.flip.set(form.get("value") == "1")
            self._apply_misc()
            return
        if action == "flicker":
            choice = form.get("value", "")
            if choice in ("50 Hz", "60 Hz"):
                self.flicker.set(choice)
                self._apply_misc()
            return
        if action == "mic":
            level_now = self._web_percent(form.get("level", ""))
            if level_now is None:
                return
            self.mic_level.set(level_now)
            self._keep_save_failure(self._save_sliders(), self._apply_mic)
            return
        if action == "mic_mute":
            self.mic_mute.set(form.get("value") == "1")
            self._apply_mic()
            return
        if action == "speaker":
            level_now = self._web_percent(form.get("level", ""))
            if level_now is None:
                return
            self.speaker_level.set(level_now)
            self._keep_save_failure(self._save_sliders(), self._apply_speaker)
            return
        if action == "record":
            self.record.set(form.get("value") == "1")
            self._apply_record()
            return
        if action in ("format", "repair", "umount"):
            # These ask for a confirm, which would open on the PC and hold
            # the browser's request: they stay in the window (#143).
            name = "Unmount" if action == "umount" else action.capitalize()
            self.status.set(f"{name} asks for a confirm: use the window on the PC")
            return
        if action == "mount":
            self._disk_action(action)
            return
        if action == "brightness":
            self._web_image("brightness", self.brightness, form)
            return
        if action == "contrast":
            self._web_image("contrast", self.contrast, form)
            return
        if action == "color":
            self._web_image("color", self.saturation, form)
            return
        if action == "sharpness":
            self._web_image("sharpness", self.sharpness, form)
            return
        if action == "copy":
            self.copy_pc.set(form.get("value") == "1")
            self._apply_copy()
            return
        if action == "segment":
            choice = form.get("value", "")
            if choice in (
                "5 min",
                "15 min",
                "30 min",
                "45 min",
                "60 min",
            ):
                self.segment.set(choice)
                self._apply_copy()
            return
        if action == "day":
            self._web_motion(self.motion_day, form)
            return
        if action == "night_level":
            self._web_motion(self.motion_night, form)
            return
        if action == "track":
            self.motion_track.set(form.get("value") == "1")
            self._apply_motion()
            return
        if action == "face":
            self.motion_face.set(form.get("value") == "1")
            self._apply_motion()
            return
        if action == "alarm":
            self.alarm.set(form.get("value") == "1")
            self._apply_alarm()
            return
        if action == "defaults":
            self._apply_defaults()
            return
        self.status.set("The camera refused the request")

    def _web_image(
        self, _name: str, variable: tk.IntVar, form: dict[str, str]
    ) -> None:
        level_now = self._web_percent(form.get("level", ""))
        if level_now is None:
            return
        variable.set(level_now)
        self._keep_save_failure(
            self._save_sliders(), lambda: self._apply_image("Picture saved")
        )

    def _web_motion(self, variable: tk.IntVar, form: dict[str, str]) -> None:
        level_now = self._web_percent(form.get("level", ""))
        if level_now is None:
            return
        variable.set(level_now)
        self._keep_save_failure(self._save_sliders(), self._apply_motion)

    def _web_save(self) -> None:
        if not self._jpeg:
            self.status.set("Take a snapshot first")
            return
        folder = self._footage_path()
        name = time.strftime("snapshot-%Y%m%d-%H%M%S.jpg")
        try:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(self._jpeg)
        except OSError as exc:
            self.status.set(f"Not saved: {_status_text(exc)}")
            return
        self.status.set("Saved " + name)

    def web_jpeg(self) -> bytes | None:
        with self._frame_lock:
            seq = self._web_seq
            raw = self._web_raw
            if raw is None:
                return None
            if self._web_sent == seq and self._web_jpeg:
                return self._web_jpeg
        width, height = raw.size
        image = raw.copy()
        image.thumbnail((1280, 720))
        box = self._motion_box
        if box is not None and width > 0 and height > 0:
            from PIL import ImageDraw

            scale_x = image.size[0] / width
            scale_y = image.size[1] / height
            x0, y0, x1, y1 = box
            ImageDraw.Draw(image).rectangle(
                (x0 * scale_x, y0 * scale_y, x1 * scale_x, y1 * scale_y),
                outline=(224, 122, 31),
                width=3,
            )
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=70)
        data = buf.getvalue()
        with self._frame_lock:
            if self._web_seq == seq:
                self._web_jpeg = data
                self._web_sent = seq
        return data


def main():
    import os

    if os.name == "nt":
        # Windows timers tick every 15.6 ms unless asked: a 16 ms tick of
        # the lead fired every 31 ms and a press's slide was drawn in 2 or
        # 3 hops; 1 ms lets timers fire on time (#253).
        import ctypes

        ctypes.windll.winmm.timeBeginPeriod(1)
    root = tk.Tk()
    view = Viewer(root)
    view.open_browser()
    root.mainloop()
