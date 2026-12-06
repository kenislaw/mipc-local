"""Review files already saved on this PC.

Orange marks a camera segment whose flag has bit 8. Ordinary
recording is 0. The high bits are a counter, so a truthy flag is
not motion. Playback reads the local file. It does not open the
live stream.
"""

import re
import threading
import time
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import ttk

from mipc_local.archive import FOOTAGE
from mipc_local.play import (
    drain,
    find_ffmpeg,
    frame_bytes,
    next_frame,
    open_player,
    stop_player,
    watch_stderr,
)

EVENT_BIT = 8
FILE_COLOR = "#3d7ea6"
MOTION_COLOR = "#e07a1f"
NOW_COLOR = "#ffe08a"
MIN_BAR_PX = 3
SPAN_LIMIT_S = 31 * 24 * 60 * 60
_ALPHABET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_."
)
_NAME = re.compile(r"^(\d{8})-(\d{6})\.mp4$")


def _stamp(moment: float) -> str:
    return datetime.fromtimestamp(moment).strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class Clip:
    path: Path
    start: float
    end: float


@dataclass(frozen=True)
class Mark:
    start: float
    end: float
    motion: bool


@dataclass(frozen=True)
class SegmentList:
    marks: tuple[Mark, ...]
    flag_known: bool


@dataclass(frozen=True)
class BarPiece:
    x: int
    width: int
    kind: str
    color: str


def _i32(value: int) -> int:
    value &= 0xFFFFFFFF
    if value >= 0x80000000:
        return value - 0x100000000
    return value


def _js_sub(text: str, start: int, end: int | None = None) -> str:
    if start < 0:
        start = 0
    if end is None:
        return text[start:]
    if end < 0:
        end = 0
    if end < start:
        start, end = end, start
    return text[start:end]


def _b64_at(text: str, pos: int, index: dict[str, int]) -> int:
    # The page uses charAt, which is empty past the end, then a zero shift.
    if pos >= len(text):
        return 0
    return index.get(text[pos], 0)


def b64_to_bytes(text: str) -> list[int]:
    index = {char: pos for pos, char in enumerate(_ALPHABET)}
    length = len(text)
    stop = length - 4 if text.endswith("-") else length
    out: list[int] = []
    pos = 0
    while pos < stop:
        first = _b64_at(text, pos, index)
        second = _b64_at(text, pos + 1, index)
        third = _b64_at(text, pos + 2, index)
        fourth = _b64_at(text, pos + 3, index)
        out.append((first << 2 | second >> 4) & 255)
        out.append((second << 4 | third >> 2) & 255)
        out.append((third << 6 | fourth) & 255)
        pos += 4
    if stop != length:
        first = _b64_at(text, pos, index)
        second = _b64_at(text, pos + 1, index)
        mark = text[pos + 2] if pos + 2 < len(text) else "-"
        out.append((first << 2 | second >> 4) & 255)
        if mark != "-":
            third = _b64_at(text, pos + 2, index)
            out.append((second << 4 | third >> 2) & 255)
    return out


def _pad4(value: int) -> str:
    text = format(value, "x")
    if len(text) == 4:
        return text
    if len(text) == 3:
        return "0" + text
    if len(text) == 2:
        return "00" + text
    return "000" + text


def _limbs(value: object) -> list[int] | None:
    if isinstance(value, list):
        return value
    if not isinstance(value, int):
        return None
    bits = format(value & 0xFFFFFFFF, "b")
    if len(bits) < 16:
        return [0, 0, 0, value]
    if len(bits) < 32:
        return [0, 0, value >> 16, value & 65535]
    return None


def _add(left: object, right: object) -> list[int]:
    one = _limbs(left)
    two = _limbs(right)
    if one is None or two is None:
        raise ValueError("limb")
    wide = (
        "0x"
        + format(one[0], "x")
        + _pad4(one[1])
        + _pad4(one[2])
        + _pad4(one[3])
    )
    high = (
        "0x"
        + format(two[0], "x")
        + _pad4(two[1])
        + _pad4(two[2])
        + _pad4(two[3])
    )
    total = format(int(wide, 16) + int(high, 16), "x")
    limbs = [0, 0, 0, 0]
    slot = 3
    while slot >= 0:
        if total:
            take = max(len(total) - 4, 0)
            limbs[slot] = int(total[take:], 16)
            total = total[:take]
        slot -= 1
    return limbs


def _widen(
    data: list[int],
    cursor: int,
    seed: int,
    extra: int,
    wide: bool,
) -> list[int]:
    origin = 5 if wide else 1
    limbs = [0, 0, 0, 0 if not isinstance(seed, int) else seed]
    for step in range(extra):
        byte = data[cursor + origin + step]
        bit = 8 * step + 12
        if bit < 16:
            limbs[3] = _i32(limbs[3] | _i32(byte << (bit - 8)))
        elif 16 < bit < 32:
            if bit < 24:
                keep = 16 - (32 - bit)
                bits = format(byte, "b")
                bits = _js_sub(bits, len(bits) - keep)
                bits += "0" * (32 - bit)
                limbs[3] = _i32(limbs[3] | int(bits or "0", 2))
                shift = 32 - bit - 8
                if shift >= 0:
                    limbs[2] = _i32(limbs[2] | (byte >> shift))
            else:
                limbs[2] = _i32(limbs[2] | _i32(byte << (bit - 24)))
        elif 32 < bit < 48:
            if bit < 40:
                keep = 16 - (48 - bit)
                bits = format(byte, "b")
                bits = _js_sub(bits, len(bits) - keep)
                bits += "0" * (48 - bit)
                limbs[2] = _i32(limbs[2] | int(bits or "0", 2))
                shift = 48 - bit - 8
                if shift >= 0:
                    limbs[1] = _i32(limbs[1] | (byte >> shift))
            else:
                limbs[1] = _i32(limbs[1] | _i32(byte << (bit - 40)))
        elif 48 < bit < 72:
            if bit < 56:
                keep = 16 - (64 - bit)
                bits = format(byte, "b") if byte else "0"
                bits = _js_sub(bits, len(bits) - keep)
                bits += "0" * (64 - bit)
                limbs[1] = _i32(limbs[1] | int(bits or "0", 2))
                shift = 64 - bit - 8
                if shift >= 0:
                    limbs[0] = _i32(limbs[0] | (byte >> shift))
            else:
                limbs[0] = _i32(limbs[0] | _i32(byte << (bit - 56)))
    return limbs


def _as_number(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def unpack_values(text: str, count: int) -> list[object] | None:
    if not isinstance(text, str) or count < 1:
        return None
    try:
        data = b64_to_bytes(text)
    except (KeyError, IndexError):
        return None
    if not data:
        return None
    raw = data[0]
    extra = raw & 15
    cursor = extra + 1
    value: object = raw >> 4
    if extra > 0:
        if 32 < 8 * extra + 4:
            try:
                value = _widen(data, 0, int(value), extra, False)
            except (IndexError, ValueError):
                return None
        else:
            for step in range(1, cursor):
                value = _i32(
                    int(value) | _i32(data[step] << (8 * (step - 1) + 4))
                )
    values: list[object] = [value]
    index = 0
    while cursor < len(data):
        if index + 1 >= count and len(values) >= count:
            break
        try:
            flag = data[cursor] >= 128
            span = data[cursor] & 127
            span = _i32(span << 8 | data[cursor + 1])
            span = _i32(span << 8 | data[cursor + 2])
            span = _i32(span << 8 | data[cursor + 3])
        except IndexError:
            return None
        cursor += 4
        if span > count or span < 0:
            return None
        big = None
        if flag:
            try:
                piece = data[cursor] >> 4
                size = data[cursor] & 15
                if 32 < 8 * size + 4:
                    big = _widen(data, cursor, 0, size, True)
                    piece = 0
                else:
                    for step in range(size):
                        piece = _i32(
                            piece
                            | _i32(
                                data[cursor + 1 + step] << (8 * step + 4)
                            )
                        )
            except (IndexError, ValueError):
                return None
            for _repeat in range(span):
                index += 1
                if index >= count:
                    return None
                previous = values[index - 1]
                if _as_number(previous) is not None and big is None:
                    values.append(_as_number(previous) + piece)
                else:
                    added = piece if big is None else big
                    try:
                        values.append(_add(previous, added))
                    except ValueError:
                        return None
            cursor += 1 + size
        elif span != 0:
            for _repeat in range(span):
                try:
                    piece = data[cursor] >> 4
                    size = data[cursor] & 15
                    step_big = None
                    if 32 < 8 * size + 4:
                        step_big = _widen(data, cursor, piece, size, True)
                    else:
                        for step in range(size):
                            piece = _i32(
                                piece
                                | _i32(
                                    data[cursor + 1 + step]
                                    << (8 * step + 4)
                                )
                            )
                except (IndexError, ValueError):
                    return None
                index += 1
                if index >= count:
                    return None
                previous = values[index - 1]
                if _as_number(previous) is not None and step_big is None:
                    values.append(int(previous) + int(piece))
                else:
                    added = piece if step_big is None else step_big
                    try:
                        values.append(_add(previous, added))
                    except ValueError:
                        return None
                cursor += 1 + size
        if len(values) >= count:
            break
    done: list[object] = []
    for item in values:
        if isinstance(item, list):
            done.append(
                "0x"
                + format(item[0], "x")
                + _pad4(item[1])
                + _pad4(item[2])
                + _pad4(item[3])
            )
        else:
            done.append(item)
    return done


def _whole(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        base = 16 if text.startswith("0x") else 10
        try:
            return int(text, base)
        except ValueError:
            return None
    return None


def _epoch(value: object) -> float | None:
    number = _whole(value)
    if number is None:
        return None
    if number > 1_000_000_000_000:
        return number / 1000.0
    if number > 1_000_000_000:
        return float(number)
    if number == 0:
        return 0.0
    return None


def _column(value: object, count: object) -> list[object] | None:
    if isinstance(value, list):
        return list(value)
    if not isinstance(value, str):
        return None
    if isinstance(count, bool) or not isinstance(count, int):
        return None
    return unpack_values(value, count)


def _segs(payload: object) -> dict[str, object] | None:
    body = payload
    if isinstance(payload, dict) and "segs_sdc" not in payload:
        nested = payload.get("data")
        if isinstance(nested, dict):
            body = nested
    if not isinstance(body, dict):
        return None
    segs = body.get("segs_sdc", body)
    if not isinstance(segs, dict):
        return None
    return segs


def parse_box_segments(payload: object) -> SegmentList | None:
    """Read one ccm_box_get flag 8 body. None means the times failed."""
    segs = _segs(payload)
    if segs is None:
        return None
    if "stm" not in segs and "etm" not in segs:
        return SegmentList((), False)
    count = segs.get("record_num")
    starts = _column(segs.get("stm"), count)
    ends = _column(segs.get("etm"), count)
    if starts is None or ends is None:
        return None
    if not starts and not ends:
        return SegmentList((), False)
    if len(starts) != len(ends):
        return None
    raw_flags = segs.get("f")
    flags = _column(raw_flags, count)
    known = (
        flags is not None
        and len(flags) == len(starts)
        and raw_flags is not None
    )
    marks: list[Mark] = []
    for index, pair in enumerate(zip(starts, ends)):
        start = _epoch(pair[0])
        end = _epoch(pair[1])
        if start is None or end is None:
            return None
        motion = False
        if known and flags is not None:
            number = _whole(flags[index])
            motion = number is not None and (number & EVENT_BIT) != 0
        marks.append(Mark(start, end, motion))
    return SegmentList(tuple(marks), known)


def motion_intervals(
    files: tuple[Clip, ...], segments: SegmentList
) -> tuple[Mark, ...]:
    """Keep event marks that overlap a saved file. Drop the rest."""
    if not segments.flag_known:
        return ()
    found: list[Mark] = []
    for mark in segments.marks:
        if not mark.motion:
            continue
        for clip in files:
            if mark.end <= mark.start:
                if clip.start <= mark.start <= clip.end:
                    found.append(Mark(mark.start, mark.start, True))
                continue
            start = max(mark.start, clip.start)
            end = min(mark.end, clip.end)
            if start < end:
                found.append(Mark(start, end, True))
    return tuple(found)


def _px(moment: float, origin: float, span: float, width: int) -> int:
    if span <= 0 or width <= 0:
        return 0
    ratio = (moment - origin) / span
    if ratio < 0:
        return 0
    if ratio > 1:
        return width
    return int(ratio * width)


def _span_piece(
    start: float,
    end: float,
    origin: float,
    span: float,
    width: int,
    kind: str,
    color: str,
) -> BarPiece:
    left = _px(start, origin, span, width)
    right = _px(end, origin, span, width)
    if right < left:
        left, right = right, left
    if right - left < MIN_BAR_PX:
        right = left + MIN_BAR_PX
    if right > width:
        right = width
        left = max(0, width - MIN_BAR_PX)
    return BarPiece(left, max(MIN_BAR_PX, right - left), kind, color)


def bar_pieces(
    files: tuple[Clip, ...],
    motions: tuple[Mark, ...],
    width: int,
    origin: float,
    span: float,
) -> tuple[BarPiece, ...]:
    pieces = [
        _span_piece(
            clip.start, clip.end, origin, span, width, "file", FILE_COLOR
        )
        for clip in files
    ]
    pieces.extend(
        _span_piece(
            mark.start,
            mark.end,
            origin,
            span,
            width,
            "motion",
            MOTION_COLOR,
        )
        for mark in motions
    )
    return tuple(pieces)


def saved_clips(folder: Path) -> tuple[Clip, ...]:
    """File name is local time. End is the file mtime when it is later."""
    if not folder.is_dir():
        return ()
    clips: list[Clip] = []
    for path in sorted(folder.glob("*.mp4")):
        if not path.is_file():
            continue
        match = _NAME.match(path.name)
        if match is None:
            continue
        stamp = match.group(1) + match.group(2)
        start = datetime.strptime(stamp, "%Y%m%d%H%M%S").timestamp()
        end = start
        try:
            modified = path.stat().st_mtime
        except OSError:
            modified = start
        if modified > start:
            end = modified
        clips.append(Clip(path, start, end))
    return tuple(clips)


def _footage_file(path: Path, folder: Path) -> Path:
    root = folder.resolve()
    chosen = path.resolve()
    if chosen.suffix.lower() != ".mp4":
        raise ValueError("Footage file must be mp4")
    if chosen != root and root not in chosen.parents:
        raise ValueError("Footage file is outside the folder")
    if chosen == root:
        raise ValueError("Footage file is outside the folder")
    return chosen


def file_command(
    ffmpeg: str, path: Path, folder: Path, offset: float
) -> list[str]:
    """CPU decode of one local file. No live stream and no CUDA."""
    if isinstance(offset, bool) or not isinstance(offset, (int, float)):
        raise ValueError("Bad footage offset")
    if offset < 0:
        offset = 0.0
    chosen = _footage_file(path, folder)
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "info",
        "-nostdin",
        "-ss",
        f"{float(offset):.3f}",
        "-re",
        "-i",
        str(chosen),
        "-map",
        "0:v:0",
        "-an",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "-",
    ]


class FootageWindow:
    def __init__(
        self,
        master: tk.Misc,
        session: object | None,
        folder: Path | None = None,
    ) -> None:
        self.session = session
        self.folder = FOOTAGE if folder is None else folder
        self.window = tk.Toplevel(master)
        self.window.withdraw()
        self.window.title("Footage")
        self.window.geometry("800x560")
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        self.status = tk.StringVar(value="No saved footage")
        self.transport = tk.StringVar(value="Start")
        self.when = tk.StringVar(value="")
        self.stage = tk.Canvas(
            self.window, background="#101010", highlightthickness=0
        )
        self.stage.grid(row=0, column=0, sticky="nsew", padx=8, pady=(8, 4))
        self.bar = tk.Canvas(
            self.window,
            width=640,
            height=28,
            background="#1c1c1c",
            highlightthickness=0,
        )
        self.bar.grid(row=1, column=0, sticky="ew", padx=8)
        self.bar.bind("<Button-1>", self._on_bar)
        self.bar.bind("<Motion>", self._on_hover)
        self.bar.bind("<Leave>", self._on_leave)
        self.bar.bind("<Configure>", lambda _event: self._redraw())
        controls = ttk.Frame(self.window)
        controls.grid(row=2, column=0, sticky="ew", padx=8, pady=(4, 0))
        ttk.Button(
            controls,
            textvariable=self.transport,
            command=self._toggle,
            width=8,
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(controls, textvariable=self.when).grid(
            row=0, column=1, sticky="w", padx=(8, 0)
        )
        ttk.Label(self.window, textvariable=self.status).grid(
            row=3, column=0, sticky="w", padx=8, pady=(4, 8)
        )
        self._clips: tuple[Clip, ...] = ()
        self._segments = SegmentList((), False)
        self._origin = 0.0
        self._span = 1.0
        self._play_gen = 0
        self._player = None
        self._cursor = 0.0
        self._play_base = 0.0
        self._play_started = 0.0
        self._alive = False
        self._run = threading.Event()
        self._hovering = False
        self._hover_x = 0
        self._clock_job: str | None = None
        self._lock = threading.Lock()
        self._latest: tuple[bytes, int, int] | None = None
        self._paint_due = False
        self._photo = None
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Destroy>", self._stop_clock, add="+")
        self.refresh()
        self._arm_clock()
        if master.winfo_viewable():
            self.window.deiconify()

    def refresh(self) -> None:
        self._clips = saved_clips(self.folder)
        self._segments = SegmentList((), False)
        if self._clips and not self._alive:
            self._cursor = self._clips[0].start
        self._redraw()
        if not self._hovering:
            self.when.set(self._now_text())
        if not self._clips:
            self.status.set("No saved footage")
            return
        self.status.set(
            "Motion marks are not available. Blue is saved footage."
        )
        if self.session is None or not hasattr(self.session, "record_spans"):
            return
        threading.Thread(target=self._load_marks, daemon=True).start()

    def show_segments(self, segments: SegmentList) -> None:
        self._segments = segments
        self._redraw()
        self.status.set(self._status_line())

    def close(self) -> None:
        self._play_gen += 1
        self._alive = False
        self._run.set()
        self._stop_clock(None)
        with self._lock:
            player = self._player
            self._player = None
        if player is not None:
            stop_player(player)
        self.window.destroy()

    def _status_line(self) -> str:
        if not self._clips:
            return "No saved footage"
        if not self._segments.flag_known:
            return (
                "Motion marks are not available. "
                "Blue is saved footage."
            )
        return "Orange is motion. Blue is saved footage."

    def _load_marks(self) -> None:
        clips = self._clips
        if not clips or self.session is None:
            return
        start = min(clip.start for clip in clips)
        end = max(clip.end for clip in clips)
        if end - start > SPAN_LIMIT_S:
            start = end - SPAN_LIMIT_S
        parsed: SegmentList | None
        try:
            payload = self.session.record_spans(start, end)
            parsed = parse_box_segments(payload)
        except Exception:
            parsed = None
        if parsed is None:
            parsed = SegmentList((), False)
        try:
            self.window.after(0, lambda found=parsed: self._apply(found))
        except tk.TclError:
            return

    def _apply(self, segments: SegmentList) -> None:
        try:
            if not self.window.winfo_exists():
                return
        except tk.TclError:
            return
        self.show_segments(segments)

    def _redraw(self) -> None:
        self.bar.delete("all")
        if not self._clips:
            return
        origin = min(clip.start for clip in self._clips)
        end = max(clip.end for clip in self._clips)
        span = end - origin
        if span <= 0:
            span = 1.0
        self._origin = origin
        self._span = span
        width = self.bar.winfo_width()
        if width < 10:
            width = 640
        motions = motion_intervals(self._clips, self._segments)
        for piece in bar_pieces(
            self._clips, motions, width, origin, span
        ):
            self.bar.create_rectangle(
                piece.x,
                4,
                piece.x + piece.width,
                24,
                fill=piece.color,
                outline="",
                tags=(piece.kind,),
            )
        self._draw_now()
        if self._hovering:
            self._draw_hover()

    def _now_text(self) -> str:
        if not self._clips:
            return ""
        return "Now " + _stamp(self._cursor)

    def _bar_width(self) -> int:
        width = self.bar.winfo_width()
        if width < 10:
            return 640
        return width

    def _moment_at(self, x: int) -> float:
        width = self._bar_width()
        span = self._span if self._span > 0 else 1.0
        return self._origin + (x / width) * span

    def _x_of(self, moment: float) -> float:
        width = self._bar_width()
        span = self._span if self._span > 0 else 1.0
        x = (moment - self._origin) / span * width
        if x < 0:
            return 0
        if x > width - 1:
            return float(width - 1)
        return x

    def _draw_now(self) -> None:
        self.bar.delete("now")
        if not self._clips:
            return
        x = self._x_of(self._cursor)
        self.bar.create_rectangle(
            x - 1,
            0,
            x + 2,
            28,
            fill=NOW_COLOR,
            outline="",
            tags=("now",),
        )

    def _draw_hover(self) -> None:
        self.bar.delete("hover")
        if not self._hovering or not self._clips:
            return
        x = self._x_of(self._moment_at(self._hover_x))
        self.bar.create_rectangle(
            x, 0, x + 1, 28, fill="#d0d0d0", outline="", tags=("hover",)
        )

    def _on_hover(self, event: tk.Event) -> None:
        if not self._clips:
            return
        self._hovering = True
        self._hover_x = int(event.x)
        self.when.set("At " + _stamp(self._moment_at(self._hover_x)))
        self._draw_hover()

    def _on_leave(self, _event: tk.Event) -> None:
        self._hovering = False
        self.bar.delete("hover")
        self.when.set(self._now_text())

    def _arm_clock(self) -> None:
        try:
            self._clock_job = self.window.after(200, self._clock)
        except tk.TclError:
            self._clock_job = None

    def _clock(self) -> None:
        try:
            if not self.window.winfo_exists():
                return
        except tk.TclError:
            return
        if self._alive and self._run.is_set():
            self._cursor = (
                self._play_base + time.monotonic() - self._play_started
            )
        self._draw_now()
        if not self._hovering:
            self.when.set(self._now_text())
        self._arm_clock()

    def _stop_clock(self, event: tk.Event | None) -> None:
        if event is not None and event.widget is not self.window:
            return
        job = self._clock_job
        self._clock_job = None
        if job is None:
            return
        try:
            self.window.after_cancel(job)
        except tk.TclError:
            return

    def _toggle(self) -> None:
        if self._alive and self._run.is_set():
            self._pause()
            return
        if self._alive:
            self._resume()
            return
        self._start_at_cursor()

    def _pause(self) -> None:
        if self._run.is_set():
            self._cursor = (
                self._play_base + time.monotonic() - self._play_started
            )
        self._run.clear()
        self.transport.set("Start")
        self.status.set("Paused")
        if not self._hovering:
            self.when.set(self._now_text())

    def _resume(self) -> None:
        self._play_base = self._cursor
        self._play_started = time.monotonic()
        self._run.set()
        self.transport.set("Pause")
        self.status.set("Playing")

    def _start_at_cursor(self) -> None:
        target = self._seek_target(self._cursor)
        if target is None:
            self.status.set("No saved footage")
            return
        clip, offset = target
        self._play(clip, offset)

    def _seek_target(self, moment: float) -> tuple[Clip, float] | None:
        for clip in self._clips:
            end = clip.end if clip.end >= clip.start else clip.start
            if clip.start <= moment <= end:
                return clip, max(0.0, moment - clip.start)
        later = [clip for clip in self._clips if clip.start > moment]
        if later:
            return later[0], 0.0
        if not self._clips:
            return None
        last = self._clips[-1]
        return last, max(0.0, last.end - last.start)

    def _on_bar(self, event: tk.Event) -> None:
        if not self._clips or self._span <= 0:
            return
        width = self.bar.winfo_width()
        if width < 1:
            return
        moment = self._origin + (event.x / width) * self._span
        for clip in self._clips:
            if clip.start <= moment <= clip.end:
                self._play(clip, moment - clip.start)
                return

    def _play(self, clip: Clip, offset: float) -> None:
        ffmpeg = find_ffmpeg()
        if ffmpeg is None:
            self.status.set("ffmpeg is not on PATH")
            return
        try:
            command = file_command(ffmpeg, clip.path, self.folder, offset)
        except ValueError:
            self.status.set("Playback stopped")
            return
        self._play_gen += 1
        generation = self._play_gen
        self._alive = True
        self._cursor = clip.start + max(0.0, float(offset))
        self._play_base = self._cursor
        self._play_started = time.monotonic()
        self._run.set()
        self.transport.set("Pause")
        self.status.set("Playing")
        with self._lock:
            previous = self._player
            self._player = None
        if previous is not None:
            stop_player(previous)
        threading.Thread(
            target=self._play_loop,
            args=(command, generation),
            daemon=True,
        ).start()

    def _play_loop(self, command: list[str], generation: int) -> None:
        player = None
        natural = False
        incomplete = False
        try:
            player = open_player(command)
            with self._lock:
                if generation != self._play_gen:
                    return
                self._player = player
            found: dict[str, tuple[int, int]] = {}
            if player.stderr is None or player.stdout is None:
                incomplete = True
                return
            threading.Thread(
                target=watch_stderr,
                args=(player.stderr, found),
                daemon=True,
            ).start()
            deadline = time.monotonic() + 4
            while "size" not in found and time.monotonic() < deadline:
                if generation != self._play_gen or player.poll() is not None:
                    break
                time.sleep(0.05)
            size = found.get("size")
            if size is None or generation != self._play_gen:
                if generation == self._play_gen and size is None:
                    incomplete = True
                return
            width, height = size
            need = frame_bytes(width, height)
            pending = bytearray()
            while generation == self._play_gen:
                if not self._run.wait(0.2):
                    continue
                if generation != self._play_gen:
                    break
                payload = next_frame(pending, player.stdout, need)
                if payload is None:
                    natural = True
                    break
                with self._lock:
                    self._latest = (payload, width, height)
                    if self._paint_due:
                        continue
                    self._paint_due = True
                self.window.after(0, lambda g=generation: self._paint(g))
        except Exception:
            natural = False
            incomplete = False
            if generation == self._play_gen:
                self._fail_later("Playback stopped")
        finally:
            if player is not None:
                stop_player(player)
                if player.stdout is not None:
                    drain(player.stdout)
            if incomplete and generation == self._play_gen:
                self._fail_later("This file is incomplete.")
            elif natural and generation == self._play_gen:
                self._finish_later(generation)

    def _fail_later(self, text: str) -> None:
        try:
            self.window.after(
                0, lambda note=text: self._play_failed(note)
            )
        except tk.TclError:
            return

    def _play_failed(self, text: str) -> None:
        self._alive = False
        self._run.clear()
        self.transport.set("Start")
        self.status.set(text)

    def _finish_later(self, generation: int) -> None:
        try:
            self.window.after(0, lambda g=generation: self._finished(g))
        except tk.TclError:
            return

    def _finished(self, generation: int) -> None:
        if generation != self._play_gen:
            return
        self._alive = False
        self._run.clear()
        self.transport.set("Start")
        self.status.set("Playback finished")

    def _paint(self, generation: int) -> None:
        if generation != self._play_gen:
            return
        with self._lock:
            item = self._latest
            self._latest = None
            self._paint_due = False
        if item is None:
            return
        payload, width, height = item
        try:
            from PIL import Image, ImageTk

            image = Image.frombytes("RGB", (width, height), payload)
            box = (
                max(self.stage.winfo_width(), 1),
                max(self.stage.winfo_height(), 1),
            )
            image.thumbnail(box, Image.BILINEAR)
            self._photo = ImageTk.PhotoImage(image)
            self.stage.delete("all")
            self.stage.create_image(
                box[0] // 2, box[1] // 2, image=self._photo
            )
        except (tk.TclError, ValueError):
            self.status.set("Playback stopped")
