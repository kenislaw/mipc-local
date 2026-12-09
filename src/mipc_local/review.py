"""Review recordings on the camera SD card.

Orange marks a segment whose flag has bit 8. Ordinary recording
is 0. The high bits are a counter, so a truthy flag is not motion.
For the copies on this PC, orange is the motion the app itself saw
while Watch ran (motionlog, #172). The bar shows one day at a time.
A click plays the saved copy in this window. The card stream
stays closed, and Watch keeps the live picture.
"""

import array
import bisect
import ctypes
import math
import os
import queue
import shutil
import subprocess
import threading
import time
import tkinter as tk
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import ttk
from typing import BinaryIO
from urllib.parse import urlparse

from mipc_local.archive import FOOTAGE, recorded_at, saved_copies
from mipc_local.guard import assert_lan_host
from mipc_local.motionlog import read_motion
from mipc_local.play import (
    READ_TIMEOUT_US,
    MotionMeter,
    drain,
    find_ffmpeg,
    frame_bytes,
    motion_word,
    next_frame,
    open_player,
    parse_video_size,
    stop_player,
)
from mipc_local.tips import HoverTip

PLAY_VOLUME = 70
EVENT_BIT = 8
FILE_COLOR = "#3d7ea6"
GAP_COLOR = "#6e6e6e"
MOTION_COLOR = "#e07a1f"
NOW_COLOR = "#ffe08a"
TICK_COLOR = "#9a9a9a"
# The bar: the recordings on top, the hour marks under them (#172).
BAR_H = 44
TRACK_TOP = 4
TRACK_BOTTOM = 24
# Zooming stops at this much time across the bar.
MIN_VIEW_S = 5 * 60
# Marks under the bar: the first of these steps that leaves this many
# pixels between two labels.
TICK_STEPS = (60, 300, 600, 900, 1800, 3600, 7200, 10800, 21600)
TICK_PX = 64
# A motion plays from this long before it, so its start is seen.
MOTION_LEAD_S = 3.0
SKIP_S = 10.0
EVENTS_TIP = (
    "Orange is motion this app saw in the live picture while Watch ran, "
    "kept in motion.txt beside the copies. The camera records all the "
    "time, so it marks no motion of its own. Click a line to play from "
    "just before that motion."
)
# The mark stops if no new picture arrives inside this gap.
PLAY_GAP_S = 0.75
MIN_BAR_PX = 3
SPAN_LIMIT_S = 31 * 24 * 60 * 60
_ALPHABET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_."
)


def _stamp(moment: float) -> str:
    return datetime.fromtimestamp(moment).strftime("%Y-%m-%d %H:%M:%S")


@dataclass(frozen=True)
class Clip:
    path: Path
    start: float
    end: float
    cid: object = None
    sid: object = None


@dataclass(frozen=True)
class Mark:
    start: float
    end: float
    motion: bool
    cid: object = None
    sid: object = None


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
    cids = _column(segs.get("cid"), count)
    sids = _column(segs.get("sid"), count)
    have_ids = (
        cids is not None
        and sids is not None
        and len(cids) == len(starts)
        and len(sids) == len(starts)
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
        cid = cids[index] if have_ids and cids is not None else None
        sid = sids[index] if have_ids and sids is not None else None
        marks.append(Mark(start, end, motion, cid, sid))
    return SegmentList(tuple(marks), known)


def _local_start(name: str) -> float | None:
    # A UTC name with a Z, or an older local one (#186).
    return recorded_at(name)


# A remux updates the file time. Do not let that time cover the next hour.
MAX_CLIP_S = 60 * 60


def _mvhd_seconds(moov: bytes) -> float | None:
    offset = 0
    limit = len(moov)
    while offset + 8 <= limit:
        size = int.from_bytes(moov[offset:offset + 4], "big")
        kind = moov[offset + 4:offset + 8]
        if size < 8 or size > limit - offset:
            return None
        if kind == b"mvhd":
            version = moov[offset + 8]
            if version == 0 and size >= 28:
                scale = int.from_bytes(moov[offset + 20:offset + 24], "big")
                duration = int.from_bytes(
                    moov[offset + 24:offset + 28], "big"
                )
            elif version == 1 and size >= 40:
                scale = int.from_bytes(moov[offset + 28:offset + 32], "big")
                duration = int.from_bytes(
                    moov[offset + 32:offset + 40], "big"
                )
            else:
                return None
            if scale <= 0 or duration <= 0:
                return None
            return duration / scale
        offset += size
    return None


def media_seconds(path: Path) -> float | None:
    """Play time from the movie header. None when the header has none."""
    try:
        # Only the head: a clip can be gigabytes and this runs per clip.
        with path.open("rb") as handle:
            blob = handle.read(262144)
    except OSError:
        return None
    offset = 0
    limit = len(blob)
    while offset + 8 <= limit:
        size = int.from_bytes(blob[offset:offset + 4], "big")
        kind = blob[offset + 4:offset + 8]
        header = 8
        if size == 1 and offset + 16 <= limit:
            size = int.from_bytes(blob[offset + 8:offset + 16], "big")
            header = 16
        if kind == b"moov" and header <= size <= limit - offset:
            return _mvhd_seconds(blob[offset + header:offset + size])
        if kind == b"mdat" or size < header or size > limit - offset:
            return None
        offset += size
    return None


def _clip_end(path: Path, start: float, size: int, modified: float) -> float:
    played = media_seconds(path)
    if played is not None and played > 0:
        return start + min(played, MAX_CLIP_S)
    if start < modified <= start + MAX_CLIP_S:
        return modified
    guess = size / 106250
    return start + min(MAX_CLIP_S, max(1.0, guess))


# A clip's end, by path, size and time written: reading each file's head
# again on every scan made opening Footage slow with many copies (#172).
_ENDS: dict[tuple[str, int, int], float] = {}


def local_clips(folder: Path) -> tuple[Clip, ...]:
    """Saved copies. The name is the start. Empty files are skipped."""
    if not folder.is_dir():
        return ()
    found: list[Clip] = []
    for path in folder.glob("*.mp4"):
        start = _local_start(path.name)
        if start is None:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        if stat.st_size < 1024:
            continue
        key = (str(path), stat.st_size, stat.st_mtime_ns)
        end = _ENDS.get(key)
        if end is None:
            end = _clip_end(path, start, stat.st_size, stat.st_mtime)
            _ENDS[key] = end
        found.append(Clip(path, start, end))
    found.sort(key=lambda clip: clip.start)
    limited: list[Clip] = []
    for index, clip in enumerate(found):
        end = clip.end
        if index + 1 < len(found) and end > found[index + 1].start:
            end = found[index + 1].start
        if end < clip.start:
            end = clip.start
        limited.append(
            Clip(clip.path, clip.start, end, clip.cid, clip.sid)
        )
    return tuple(limited)


def gap_intervals(
    files: tuple[Clip, ...],
) -> tuple[tuple[float, float], ...]:
    """Stretches with no file, in the same order as the files."""
    if len(files) < 2:
        return ()
    ordered = tuple(sorted(files, key=lambda clip: clip.start))
    gaps: list[tuple[float, float]] = []
    previous = ordered[0].end
    for clip in ordered[1:]:
        if clip.start > previous:
            gaps.append((previous, clip.start))
        if clip.end > previous:
            previous = clip.end
    return tuple(gaps)


def local_at(
    clips: tuple[Clip, ...], moment: float
) -> tuple[Clip, float] | None:
    """The latest copy that contains moment, and how far into it."""
    found: tuple[Clip, float] | None = None
    for clip in clips:
        end = clip.end if clip.end >= clip.start else clip.start
        if clip.start <= moment <= end:
            found = (clip, max(0.0, moment - clip.start))
    return found


def card_clips(segments: SegmentList) -> tuple[Clip, ...]:
    """One bar entry per card segment. A missing id cannot be played."""
    clips: list[Clip] = []
    for mark in segments.marks:
        if mark.cid is None or mark.sid is None:
            continue
        end = mark.end if mark.end >= mark.start else mark.start
        clips.append(Clip(Path("."), mark.start, end, mark.cid, mark.sid))
    return tuple(clips)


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


def _in_view(start: float, end: float, origin: float, span: float) -> bool:
    """Whether any of start to end is on the bar: a piece off the bar
    would otherwise be drawn squeezed against its edge (#172)."""
    return max(start, end) >= origin and min(start, end) <= origin + span


def bar_pieces(
    files: tuple[Clip, ...],
    motions: tuple[Mark, ...],
    width: int,
    origin: float,
    span: float,
) -> tuple[BarPiece, ...]:
    pieces = [
        _span_piece(start, end, origin, span, width, "gap", GAP_COLOR)
        for start, end in gap_intervals(files)
        if _in_view(start, end, origin, span)
    ]
    pieces.extend(
        _span_piece(
            clip.start, clip.end, origin, span, width, "file", FILE_COLOR
        )
        for clip in files
        if _in_view(clip.start, clip.end, origin, span)
    )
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
        if _in_view(mark.start, mark.end, origin, span)
    )
    return tuple(pieces)


def day_start(moment: float) -> float:
    """Local midnight at or before moment."""
    day = datetime.fromtimestamp(moment).date()
    return datetime(day.year, day.month, day.day).timestamp()


def next_day(start: float) -> float:
    """The local midnight after the day that starts at start: 23 or 25
    hours on, on a clock change."""
    day = datetime.fromtimestamp(start).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day).timestamp()


def footage_days(clips: tuple[Clip, ...]) -> tuple[float, ...]:
    """The days that hold a recording, newest first. A copy across
    midnight is on both days."""
    days: set[float] = set()
    for clip in clips:
        day = day_start(clip.start)
        last = day_start(max(clip.start, clip.end - 0.001))
        days.add(day)
        while day < last:
            day = next_day(day)
            days.add(day)
    return tuple(sorted(days, reverse=True))


def _length(seconds: float) -> str:
    seconds = int(round(seconds))
    if seconds < 1:
        return "<1 s"
    if seconds < 60:
        return f"{seconds} s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {rest} s" if rest else f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes else f"{hours} h"


def day_label(
    day: float, clips: tuple[Clip, ...], motions: tuple[Mark, ...]
) -> str:
    """The day, how much of it is recorded, and how many motions."""
    end = next_day(day)
    recorded = sum(
        max(0.0, min(clip.end, end) - max(clip.start, day)) for clip in clips
    )
    count = sum(1 for mark in motions if day <= mark.start < end)
    name = datetime.fromtimestamp(day).strftime("%a %d %b %Y")
    word = "motion" if count == 1 else "motions"
    return f"{name}: {_length(recorded)} recorded, {count} {word}"


def view_zoom(
    origin: float,
    span: float,
    anchor: float,
    factor: float,
    day: float,
    length: float,
) -> tuple[float, float]:
    """The bar's new time range: factor times as long, the anchor kept
    under the pointer, and inside the day."""
    new = min(max(span * factor, MIN_VIEW_S), length)
    ratio = (anchor - origin) / span if span > 0 else 0.5
    ratio = min(max(ratio, 0.0), 1.0)
    start = anchor - ratio * new
    start = min(max(start, day), day + length - new)
    return start, new


def bar_ticks(
    origin: float, span: float, width: int
) -> tuple[tuple[int, str], ...]:
    """Marks and clock labels under the bar, evenly apart."""
    if span <= 0 or width <= 0:
        return ()
    step = TICK_STEPS[-1]
    for size in TICK_STEPS:
        if size / span * width >= TICK_PX:
            step = size
            break
    # Counted on the wall clock, so on a clock-change day the marks
    # still fall on the hour.
    base = datetime.fromtimestamp(day_start(origin))
    count = max(0, math.floor((origin - base.timestamp()) / step) - 2)
    found: list[tuple[int, str]] = []
    while True:
        wall = base + timedelta(seconds=count * step)
        count += 1
        moment = wall.timestamp()
        if moment > origin + span:
            break
        if moment < origin or (found and int((moment - origin) / span * width) <= found[-1][0]):
            continue
        # The label from the real moment: on a spring-forward day the
        # missing hour's wall times would read an hour early.
        label = (
            "24:00"
            if wall.date() > base.date()
            else datetime.fromtimestamp(moment).strftime("%H:%M")
        )
        found.append((int((moment - origin) / span * width), label))
    return tuple(found)


def local_motion(
    clips: tuple[Clip, ...], spans: tuple[tuple[float, float, int], ...]
) -> tuple[Mark, ...]:
    """The app's own motion log, kept where a copy covers it: one mark
    per stretch, also across two copies. The copies are in time order
    and do not overlap, so each stretch looks only at its neighbours: a
    month of copies and stretches stays quick."""
    ordered = sorted(clips, key=lambda clip: clip.start)
    starts = [clip.start for clip in ordered]
    found: list[Mark] = []
    for start, end, _peak in spans:
        end = max(start, end)
        index = bisect.bisect_right(starts, end) - 1
        first = last = None
        while index >= 0 and max(ordered[index].end, ordered[index].start) >= start:
            clip = ordered[index]
            first = clip.start
            if last is None:
                last = max(clip.end, clip.start)
            index -= 1
        if first is not None and last is not None:
            found.append(Mark(max(start, first), min(end, last), True))
    return tuple(found)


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


def _player_files() -> tuple[tuple[str, Path], ...]:
    found: list[tuple[str, Path]] = []
    program = os.environ.get("ProgramFiles")
    if program:
        found.append(("mpv", Path(program) / "MPV Player" / "mpv.exe"))
        found.append(("vlc", Path(program) / "VideoLAN" / "VLC" / "vlc.exe"))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        found.append(("mpv", Path(local) / "Programs" / "mpv" / "mpv.exe"))
    return tuple(found)


def find_player(
    which: Callable[[str], str | None] = shutil.which,
    extra: tuple[tuple[str, Path], ...] | None = None,
) -> tuple[str, str] | None:
    """mpv, then VLC, then ffplay. None when this PC has no player."""
    for kind in ("mpv", "vlc", "ffplay"):
        found = which(kind)
        if found:
            return kind, found
    paths = _player_files() if extra is None else extra
    for kind, path in paths:
        if path.is_file():
            return kind, str(path)
    return None


def player_command(
    kind: str,
    exe: str,
    path: Path,
    folder: Path,
    offset: float,
    volume: int,
) -> list[str]:
    """Open one saved copy. The player supplies seek, pause, and volume."""
    if isinstance(offset, bool) or not isinstance(offset, (int, float)):
        raise ValueError("Bad footage offset")
    if isinstance(volume, bool) or not isinstance(volume, int):
        raise ValueError("Bad footage volume")
    if offset < 0:
        offset = 0.0
    if volume < 0:
        volume = 0
    if volume > 100:
        volume = 100
    chosen = _footage_file(path, folder)
    start = f"{float(offset):.3f}"
    if kind == "mpv":
        return [
            exe,
            "--no-terminal",
            f"--start={start}",
            f"--volume={volume}",
            str(chosen),
        ]
    if kind == "vlc":
        return [exe, "--play-and-exit", f"--start-time={start}", str(chosen)]
    if kind == "ffplay":
        return [exe, "-ss", start, "-autoexit", str(chosen)]
    raise ValueError("No video player is installed")


def _write_playlist(folder: Path, files: tuple[Path, ...]) -> Path:
    dest = folder / ".finalize" / "playlist.m3u"
    dest.parent.mkdir(parents=True, exist_ok=True)
    text = "\n".join(str(path) for path in files) + "\n"
    dest.write_text(text, encoding="utf-8")
    return dest


def playlist_command(
    kind: str,
    exe: str,
    folder: Path,
    volume: int,
) -> list[str]:
    """Open every saved copy. Playback starts at the newest file."""
    if isinstance(volume, bool) or not isinstance(volume, int):
        raise ValueError("Bad footage volume")
    if volume < 0:
        volume = 0
    if volume > 100:
        volume = 100
    copies = saved_copies(folder)
    if not copies:
        raise ValueError("No saved footage")
    chosen = tuple(_footage_file(path, folder) for path in copies)
    if kind == "mpv":
        listing = _write_playlist(folder, chosen)
        start = str(len(chosen) - 1)
        return [
            exe,
            "--no-terminal",
            f"--volume={volume}",
            f"--playlist-start={start}",
            f"--playlist={listing}",
        ]
    if kind == "vlc":
        return [exe, "--play-and-exit", str(chosen[-1])]
    if kind == "ffplay":
        return [exe, "-autoexit", str(chosen[-1])]
    raise ValueError("No video player is installed")


def _moov_has_audio(payload: bytes) -> bool:
    """True when a movie header names an audio handler."""
    start = 0
    while True:
        at = payload.find(b"hdlr", start)
        if at < 0 or at + 16 > len(payload):
            return False
        if payload[at + 12:at + 16] == b"soun":
            return True
        start = at + 4


def _file_has_audio(path: Path) -> bool:
    """True when the movie header, before the picture, names audio."""
    try:
        handle = path.open("rb")
    except OSError:
        return False
    with handle:
        offset = 0
        while offset < 8_000_000:
            handle.seek(offset)
            header = handle.read(8)
            if len(header) < 8:
                return False
            size = int.from_bytes(header[:4], "big")
            kind = header[4:8]
            header_len = 8
            if size == 1:
                extra = handle.read(8)
                if len(extra) < 8:
                    return False
                size = int.from_bytes(extra, "big")
                header_len = 16
            if size < header_len or size > 8_000_000:
                return False
            if kind == b"mdat":
                return False
            if kind == b"moov":
                payload = handle.read(size - header_len)
                return _moov_has_audio(payload)
            offset += size
    return False


def file_command(
    ffmpeg: str,
    path: Path,
    folder: Path,
    offset: float,
    pipe: str | None = None,
) -> list[str]:
    """CPU decode of one local file. No live stream and no CUDA.

    A pipe adds 48 kHz stereo sound in this same window when the
    file has an audio track. No track means picture only.
    """
    if isinstance(offset, bool) or not isinstance(offset, (int, float)):
        raise ValueError("Bad footage offset")
    if offset < 0:
        offset = 0.0
    if pipe is not None and not _pipe_name(pipe):
        raise ValueError("Playback stopped")
    chosen = _footage_file(path, folder)
    audio: str | None = None
    if pipe is not None and _file_has_audio(chosen):
        audio = pipe
    command = [ffmpeg]
    if audio is not None:
        command.append("-y")
    command.extend(
        [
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
        ]
    )
    if audio is None:
        command.extend(
            ["-an", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
        )
        return command
    command.extend(
        [
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
            "-map",
            "0:a:0?",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-f",
            "s16le",
            audio,
        ]
    )
    return command


def _rtmp(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme != "rtmp" or not parsed.hostname:
        raise ValueError("Playback stopped")
    assert_lan_host(parsed.hostname)


def _pipe_name(path: str) -> bool:
    prefix = "\\\\.\\pipe\\mipc-replay-"
    if not path.startswith(prefix):
        return False
    rest = path[len(prefix):]
    if "-" not in rest:
        return False
    return rest.replace("-", "").isdigit()


def card_command(ffmpeg: str, url: str, pipe: str | None) -> list[str]:
    """One process for one card segment. No CUDA and no live token."""
    _rtmp(url)
    command = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "info",
        "-nostdin",
        "-analyzeduration",
        "1000000",
        "-probesize",
        "32768",
        "-rw_timeout",
        READ_TIMEOUT_US,
        "-i",
        url,
        "-map",
        "0:v:0",
        "-flush_packets",
        "1",
    ]
    if pipe is None:
        command.extend(
            ["-an", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"]
        )
        return command
    if not _pipe_name(pipe):
        raise ValueError("Playback stopped")
    command.extend(
        [
            "-pix_fmt",
            "rgb24",
            "-f",
            "rawvideo",
            "-",
            "-map",
            "0:a:0?",
            "-ac",
            "2",
            "-ar",
            "48000",
            "-f",
            "s16le",
            pipe,
        ]
    )
    return command


def stage_box(
    canvas_w: int, canvas_h: int, window_w: int, window_h: int
) -> tuple[int, int]:
    """Keep a frame visible before the canvas has a real size."""
    if canvas_w >= 64 and canvas_h >= 64:
        return canvas_w, canvas_h
    return max(window_w - 20, 640), max(int(window_h * 0.7), 360)


def scale_pcm(payload: bytes, volume: int) -> bytes:
    """Scale signed 16-bit little-endian samples. 0 is silence."""
    if isinstance(volume, bool) or not isinstance(volume, int):
        volume = 0
    if volume < 0:
        volume = 0
    if volume > 100:
        volume = 100
    count = len(payload) // 2
    if count == 0:
        return b""
    if volume == 0:
        return b"\x00" * (count * 2)
    if volume == 100:
        return payload[: count * 2]
    samples = array.array("h")
    samples.frombytes(payload[: count * 2])
    factor = volume / 100.0
    for index in range(count):
        value = int(samples[index] * factor)
        if value > 32767:
            value = 32767
        elif value < -32768:
            value = -32768
        samples[index] = value
    return samples.tobytes()


def _kernel():
    library = ctypes.WinDLL("kernel32", use_last_error=True)
    library.CreateNamedPipeW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    library.CreateNamedPipeW.restype = wintypes.HANDLE
    library.ConnectNamedPipe.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    library.ConnectNamedPipe.restype = wintypes.BOOL
    library.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    library.ReadFile.restype = wintypes.BOOL
    library.CloseHandle.argtypes = [wintypes.HANDLE]
    library.CloseHandle.restype = wintypes.BOOL
    library.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    library.CancelIoEx.restype = wintypes.BOOL
    return library


def _create_pipe(path: str):
    # Duplex so ffmpeg can open the existing pipe with -y.
    handle = _kernel().CreateNamedPipeW(
        path, 3, 0, 1, 65536, 65536, 0, None
    )
    invalid = int(ctypes.c_void_p(-1).value or 0)
    if int(handle) in (0, invalid, 0xFFFFFFFF):
        return None
    return handle


class _Speaker:
    """Play 48 kHz stereo s16le on the default Windows device."""

    def __init__(self) -> None:
        self._ok = False
        self._handle = ctypes.c_void_p()
        self._winmm = None
        if os.name != "nt":
            return
        self._winmm = ctypes.WinDLL("winmm")
        fmt = _WaveFormat(1, 2, 48000, 192000, 4, 16, 0)
        opened = self._winmm.waveOutOpen(
            ctypes.byref(self._handle),
            ctypes.c_uint(0xFFFFFFFF),
            ctypes.byref(fmt),
            None,
            None,
            wintypes.DWORD(0),
        )
        self._ok = opened == 0
        self._busy: list[tuple[object, _WaveHeader]] = []

    @property
    def ok(self) -> bool:
        """Whether a sound device opened. Off Windows there is none."""
        return self._ok

    def write(self, payload: bytes) -> None:
        """Queue sound. Drop a chunk rather than block the picture."""
        if not self._ok or not payload or self._winmm is None:
            return
        self._reap()
        if len(self._busy) >= 4:
            return
        data = ctypes.create_string_buffer(payload)
        header = _WaveHeader()
        header.lpData = ctypes.cast(data, ctypes.c_void_p)
        header.dwBufferLength = len(payload)
        size = ctypes.sizeof(header)
        if self._winmm.waveOutPrepareHeader(
            self._handle, ctypes.byref(header), size
        ):
            return
        if self._winmm.waveOutWrite(
            self._handle, ctypes.byref(header), size
        ):
            self._winmm.waveOutUnprepareHeader(
                self._handle, ctypes.byref(header), size
            )
            return
        self._busy.append((data, header))

    def _reap(self) -> None:
        if self._winmm is None:
            return
        kept: list[tuple[object, _WaveHeader]] = []
        for item in self._busy:
            _data, header = item
            if header.dwFlags & 1:
                self._winmm.waveOutUnprepareHeader(
                    self._handle, ctypes.byref(header), ctypes.sizeof(header)
                )
            else:
                kept.append(item)
        self._busy = kept

    def close(self) -> None:
        if not self._ok or self._winmm is None:
            return
        self._winmm.waveOutReset(self._handle)
        self._reap()
        for _data, header in self._busy:
            self._winmm.waveOutUnprepareHeader(
                self._handle,
                ctypes.byref(header),
                ctypes.sizeof(header),
            )
        self._busy.clear()
        self._winmm.waveOutClose(self._handle)
        self._ok = False


class _WaveFormat(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WaveHeader(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_void_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", ctypes.c_size_t),
    ]


class CardAudio:
    """Read PCM from one pipe and apply the current sound level."""

    def __init__(
        self,
        path: str,
        level: Callable[[], int],
        playing: threading.Event,
    ) -> None:
        self.path = path
        # Why no sound can play, set by the sound thread and read by the
        # window's clock on its own thread: the sound thread never calls
        # into Tk, which could stall a stop() that joins it (#162 review).
        self.problem = ""
        self._level = level
        self._playing = playing
        self._quit = threading.Event()
        self._ready = threading.Event()
        self._handle: object | None = None
        # The pipe is cancelled from stop() and closed by the loop: never
        # one after the other on a handle value Windows may reuse (#188).
        self._handle_lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._loop, name="mipc-replay-audio", daemon=True
        )

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(2)

    def _say(self, text: str) -> None:
        self.problem = text

    def stop(self) -> None:
        self._quit.set()
        # This event is the shared run flag. Do not set it.
        with self._handle_lock:
            handle = self._handle
            if handle is not None:
                _kernel().CancelIoEx(handle, None)
        try:
            with open(self.path, "wb", buffering=0) as pipe:
                pipe.write(b"")
        except OSError:
            pass
        self._thread.join(timeout=2)

    def _loop(self) -> None:
        handle = _create_pipe(self.path)
        self._handle = handle
        self._ready.set()
        if handle is None:
            self._say("no sound: the sound pipe did not open")
            return
        kernel = _kernel()
        speaker = _Speaker()
        if not speaker.ok:
            self._say("no sound device")
        leftover = b""
        try:
            kernel.ConnectNamedPipe(handle, None)
            buffer = ctypes.create_string_buffer(8192)
            count = wintypes.DWORD()
            while not self._quit.is_set():
                if not self._playing.wait(0.2):
                    continue
                if self._quit.is_set():
                    return
                ok = kernel.ReadFile(
                    handle, buffer, 8192, ctypes.byref(count), None
                )
                if not ok or count.value == 0:
                    return
                chunk = leftover + buffer.raw[: count.value]
                leftover = b""
                if len(chunk) % 2:
                    leftover = chunk[-1:]
                    chunk = chunk[:-1]
                speaker.write(scale_pcm(chunk, self._level()))
        finally:
            speaker.close()
            with self._handle_lock:
                self._handle = None
                kernel.CloseHandle(handle)


OPENING = "Opening the copy on this PC..."
PLAYING = "Playing the copy on this PC."


# ffmpeg lines that say something went wrong, not progress or stream info.
_ERROR_WORDS = ("error", "invalid", "partial file", "corrupt", "no such file", "failed")


def _watch_errors(stream: BinaryIO, found: dict, last: list[str]) -> None:
    """Like play.watch_stderr, and keep ffmpeg's last error line for a
    failure message (#157). ``found["partial"]`` marks a copy that ends
    early: ffmpeg still exits 0 for it."""
    for raw in iter(stream.readline, b""):
        line = raw.decode("utf-8", "replace").strip()
        lowered = line.lower()
        if any(word in lowered for word in _ERROR_WORDS):
            last[:] = [line]
        if "partial file" in lowered:
            found["partial"] = (1, 1)
        if "size" not in found:
            size = parse_video_size(line)
            if size is not None:
                found["size"] = size


def ffmpeg_reason(last: list[str]) -> str:
    """The end of ffmpeg's last line, short, with no address in it."""
    if not last:
        return ""
    line = last[0]
    if "://" in line:
        return ""
    # "[mov @ 0x..] stream 0, offset 0x561dd: partial file" -> "partial file"
    line = line.rsplit(": ", 1)[-1].strip()
    if line.startswith("[") and "] " in line:
        line = line.split("] ", 1)[1]
    return line[:100]


def stopped(last: list[str]) -> str:
    reason = ffmpeg_reason(last)
    return f"Playback stopped: {reason}" if reason else "Playback stopped"


# Focus reads the folder again at most this often, in seconds.
RESCAN_S = 10.0


class FootageWindow:
    def __init__(
        self,
        master: tk.Misc,
        session: object | None,
        folder: Path | None = None,
        begin: Callable[[], float] | None = None,
        hold: Callable[[], None] | None = None,
        end: Callable[[], None] | None = None,
        notice: Callable[[str, str], object] | None = None,
    ) -> None:
        self.session = session
        self.folder = FOOTAGE if folder is None else folder
        self._begin = begin
        self._hold = hold
        self._end = end
        self._notice = notice
        self._yielded = False
        self._opened = False
        self._level = 70
        self._audio: CardAudio | None = None
        self.window = tk.Toplevel(master)
        self.window.withdraw()
        self.window.title("Footage")
        self.window.geometry("980x660")
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        self.status = tk.StringVar(value="")
        # When the folder was last read: focus reads it again, at most
        # this often, so footage recorded meanwhile appears (#157).
        self._scanned_at = 0.0
        self.transport = tk.StringVar(value="Start")
        self.when = tk.StringVar(value="")
        self.volume = tk.IntVar(value=70)
        self.sound = tk.StringVar(value="Sound 70%")
        self._sound_note = ""
        self.motion = tk.StringVar(value="Sampled still")
        self._motion = MotionMeter()
        self._from_copy = False
        self.stage = tk.Canvas(
            self.window, background="#101010", highlightthickness=0
        )
        self.stage.grid(row=0, column=0, sticky="nsew", padx=(8, 4), pady=(8, 4))
        self._shown: tuple[bytes, int, int] | None = None
        self._tips: list[HoverTip] = []
        # The day's motions, beside the picture: a click plays one (#172).
        side = ttk.Frame(self.window)
        side.grid(row=0, column=1, sticky="ns", padx=(4, 8), pady=(8, 4))
        side.rowconfigure(1, weight=1)
        self.events_title = tk.StringVar(value="Motion")
        title = ttk.Label(side, textvariable=self.events_title)
        title.grid(row=0, column=0, columnspan=2, sticky="w")
        self._tips.append(HoverTip(title, EVENTS_TIP))
        self.events = tk.Listbox(
            side, width=22, activestyle="dotbox", exportselection=False
        )
        self.events.grid(row=1, column=0, sticky="ns")
        self._tips.append(HoverTip(self.events, EVENTS_TIP))
        roll = ttk.Scrollbar(side, orient="vertical", command=self.events.yview)
        roll.grid(row=1, column=1, sticky="ns")
        self.events.configure(yscrollcommand=roll.set)
        self.events.bind("<<ListboxSelect>>", self._on_event)
        jumps = ttk.Frame(side)
        jumps.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        jumps.columnconfigure((0, 1), weight=1)
        earlier = ttk.Button(
            jumps, text="< Motion", command=lambda: self._jump_motion(-1)
        )
        earlier.grid(row=0, column=0, sticky="ew")
        later = ttk.Button(
            jumps, text="Motion >", command=lambda: self._jump_motion(1)
        )
        later.grid(row=0, column=1, sticky="ew", padx=(4, 0))
        self._tips.append(HoverTip(earlier, "Plays the motion before the one shown, on any day."))
        self._tips.append(HoverTip(later, "Plays the next motion after the one shown, on any day."))
        # Which day, and how much of it the bar shows (#172).
        find = ttk.Frame(self.window)
        find.grid(row=1, column=0, columnspan=2, sticky="ew", padx=8, pady=(4, 0))
        older = ttk.Button(find, text="<", width=3, command=lambda: self._step_day(-1))
        older.grid(row=0, column=0)
        self.day = tk.StringVar(value="")
        self.day_box = ttk.Combobox(
            find, textvariable=self.day, state="readonly", width=44
        )
        self.day_box.grid(row=0, column=1, padx=4)
        self.day_box.bind("<<ComboboxSelected>>", self._on_day)
        newer = ttk.Button(find, text=">", width=3, command=lambda: self._step_day(1))
        newer.grid(row=0, column=2)
        self._tips.append(HoverTip(
            older,
            "The day before, with footage: days with no copy on this PC are "
            "skipped. When nothing plays, the mark goes to its first recording.",
        ))
        self._tips.append(HoverTip(
            newer,
            "The day after, with footage: days with no copy on this PC are "
            "skipped. When nothing plays, the mark goes to its first recording.",
        ))
        self._tips.append(HoverTip(
            self.day_box,
            "Days with footage on this PC, newest first: how much of each "
            "is recorded, and how many motions.",
        ))
        for column, (text, command, tip) in enumerate(
            (
                ("Zoom in", lambda: self._zoom(0.5), "Half as much time across the bar. The mouse wheel on the bar zooms too."),
                ("Zoom out", lambda: self._zoom(2.0), "Twice as much time across the bar, up to the whole day."),
                ("Whole day", self._whole_day, "The whole day across the bar again, after Zoom in or the mouse wheel."),
            ),
            start=3,
        ):
            button = ttk.Button(find, text=text, command=command)
            button.grid(row=0, column=column, padx=(12 if column == 3 else 4, 0))
            self._tips.append(HoverTip(button, tip))
        self.showing = tk.StringVar(value="")
        ttk.Label(find, textvariable=self.showing).grid(
            row=0, column=6, sticky="w", padx=(12, 0)
        )
        self.bar = tk.Canvas(
            self.window,
            width=640,
            height=BAR_H,
            background="#1c1c1c",
            highlightthickness=0,
        )
        self.bar.grid(row=2, column=0, columnspan=2, sticky="ew", padx=8, pady=(4, 0))
        self.bar.bind("<Button-1>", self._on_bar)
        self.bar.bind("<Motion>", self._on_hover)
        self.bar.bind("<Leave>", self._on_leave)
        self.bar.bind("<MouseWheel>", self._on_wheel)
        self.bar.bind("<Configure>", lambda _event: self._redraw())
        self.stage.bind("<Configure>", self._on_stage)
        controls = ttk.Frame(self.window)
        controls.grid(row=3, column=0, columnspan=2, sticky="ew", padx=8, pady=(4, 0))
        controls.columnconfigure(5, weight=1)
        back = ttk.Button(
            controls, text="-10 s", width=6, command=lambda: self._skip(-SKIP_S)
        )
        back.grid(row=0, column=0, sticky="w")
        transport = ttk.Button(
            controls,
            textvariable=self.transport,
            command=self._toggle,
            width=8,
        )
        transport.grid(row=0, column=1, sticky="w", padx=(4, 0))
        ahead = ttk.Button(
            controls, text="+10 s", width=6, command=lambda: self._skip(SKIP_S)
        )
        ahead.grid(row=0, column=2, sticky="w", padx=(4, 0))
        self._tips.append(HoverTip(
            back,
            "Moves the play mark 10 seconds back. While a recording plays "
            "or is paused, it plays on from there.",
        ))
        self._tips.append(HoverTip(
            transport,
            "Start plays the copies on this PC from the mark on the bar; in a "
            "gap, from the next recording. While it plays this is Pause, which "
            "holds the picture; Start then goes on from there.",
        ))
        self._tips.append(HoverTip(
            ahead,
            "Moves the play mark 10 seconds ahead. While a recording plays "
            "or is paused, it plays on from there.",
        ))
        ttk.Label(controls, textvariable=self.when).grid(
            row=0, column=3, sticky="w", padx=(8, 0)
        )
        ttk.Label(controls, textvariable=self.motion).grid(
            row=0, column=4, sticky="w", padx=(8, 0)
        )
        legend = ttk.Frame(controls)
        legend.grid(row=0, column=5, sticky="e")
        for color, text in (
            (FILE_COLOR, "recorded"),
            (MOTION_COLOR, "motion"),
            (GAP_COLOR, "no recording"),
        ):
            tk.Label(legend, text="\u25a0", foreground=color).pack(side="left")
            ttk.Label(legend, text=text).pack(side="left", padx=(0, 8))
        sound = ttk.Frame(self.window)
        sound.grid(row=4, column=0, columnspan=2, sticky="ew", padx=8, pady=(4, 0))
        sound.columnconfigure(1, weight=1)
        ttk.Label(sound, textvariable=self.sound, width=12).grid(
            row=0, column=0, sticky="w"
        )
        scale = ttk.Scale(
            sound,
            from_=0,
            to=100,
            variable=self.volume,
            command=self._on_sound,
        )
        scale.grid(row=0, column=1, sticky="ew", padx=(8, 0))
        ttk.Label(self.window, textvariable=self.status).grid(
            row=5, column=0, columnspan=2, sticky="w", padx=8, pady=(4, 8)
        )
        self._clips: tuple[Clip, ...] = ()
        self._segments = SegmentList((), False)
        self._origin = 0.0
        self._span = 1.0
        # The days with footage, newest first, and the one on the bar.
        self._days: tuple[float, ...] = ()
        self._day_at: float | None = None
        self._local_spans: tuple[tuple[float, float, int], ...] = ()
        self._marks: tuple[Mark, ...] = ()
        self._listed: list[Mark] = []
        # Whether the playing moment was on the bar at the last tick.
        self._was_shown = False
        self._play_gen = 0
        self._player = None
        self._ffmpeg_lookup = find_ffmpeg
        self._cursor = 0.0
        self._play_base = 0.0
        self._play_started = 0.0
        self._frame_at = 0.0
        self._alive = False
        self._run = threading.Event()
        self._hovering = False
        self._hover_x = 0
        self._clock_job: str | None = None
        self._card_gen = 0
        self._pending: tuple[int, SegmentList] | None = None
        self._card_job: str | None = None
        self._lock = threading.Lock()
        self._latest: tuple[int, bytes, int, int] | None = None
        self._paint_due = False
        self._photo = None
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind("<Destroy>", self._stop_clock, add="+")
        self.window.bind("<FocusIn>", self._focus_scan, add="+")
        self.refresh()
        self._arm_clock()
        if master.winfo_viewable():
            self.window.deiconify()

    def refresh(self) -> None:
        self._card_gen += 1
        self._pending = None
        self._cancel_card()
        self._clips = local_clips(self.folder)
        self._local_spans = read_motion(self.folder)
        self._scanned_at = time.monotonic()
        self._segments = SegmentList((), False)
        if self._clips and not self._alive and self._day_at is None:
            self._cursor = self._clips[-1].start
        self._sort_days()
        self._redraw()
        if not self._hovering:
            self.when.set(self._now_text() if self._clips else "")
        # A clip playing keeps its line; so does a failure (#157).
        if not self._alive:
            self.status.set(self._status_line())

    def _focus_scan(self, event: tk.Event) -> None:
        if event.widget is not self.window:
            return
        if time.monotonic() - self._scanned_at < RESCAN_S:
            return
        self.refresh()

    def _can_list(self) -> bool:
        if self.session is None or not hasattr(self.session, "record_spans"):
            return False
        connected = getattr(self.session, "connected", None)
        if not callable(connected):
            return True
        try:
            return bool(connected())
        except Exception:
            return False

    def show_segments(self, segments: SegmentList) -> None:
        self._segments = segments
        self._clips = card_clips(segments)
        if self._clips and not self._alive:
            self._cursor = self._clips[0].start
        self._sort_days()
        self._redraw()
        if not self._hovering:
            self.when.set(self._now_text())
        self.status.set(self._status_line())

    def close(self) -> None:
        self._play_gen += 1
        self._card_gen += 1
        self._alive = False
        self._run.set()
        self._stop_clock(None)
        self._cancel_card()
        self._stop_audio()
        had = False
        with self._lock:
            player = self._player
            self._player = None
            had = self._opened
        if player is not None:
            stop_player(player)
        if had and self._hold is not None:
            self._hold()
        if self._yielded and self._end is not None:
            self._yielded = False
            self._end()
        self.window.destroy()

    def _on_sound(self, _value: str) -> None:
        try:
            level = int(float(self.volume.get()))
        except (tk.TclError, ValueError):
            return
        if level < 0:
            level = 0
        if level > 100:
            level = 100
        self._level = level
        self.sound.set(self._sound_text())

    def _sound_text(self) -> str:
        """The level, and why nothing plays when nothing does (#157)."""
        if self._sound_note:
            return f"Sound {self._level}% ({self._sound_note})"
        return f"Sound {self._level}%"

    def _sound_check(self) -> None:
        """Show why the current play's sound cannot play, once, and
        never over the clip's own "none in this clip"."""
        with self._lock:
            audio = self._audio
        if audio is None or not audio.problem or self._sound_note:
            return
        self._sound_note = audio.problem
        self.sound.set(self._sound_text())

    def _status_line(self) -> str:
        if self._clips:
            return "Grey has no recording."
        # This window plays the copies on this PC only (#157).
        if not self.folder.is_dir():
            return f"Folder not found: {self.folder}"
        return f"No saved footage in {self.folder}"

    def _schedule_card(self) -> None:
        self._cancel_card()
        try:
            self._card_job = self.window.after(50, self._poll_card)
        except tk.TclError:
            self._card_job = None

    def _cancel_card(self) -> None:
        if self._card_job is None:
            return
        try:
            self.window.after_cancel(self._card_job)
        except tk.TclError:
            pass
        self._card_job = None

    def _poll_card(self) -> None:
        self._card_job = None
        try:
            if not self.window.winfo_exists():
                return
        except tk.TclError:
            return
        item = self._pending
        if item is None or item[0] != self._card_gen:
            self._schedule_card()
            return
        self._pending = None
        self.show_segments(item[1])

    def _load_card(self, generation: int) -> None:
        if self.session is None:
            return
        end = time.time()
        start = end - SPAN_LIMIT_S
        parsed: SegmentList | None
        try:
            payload = self.session.record_spans(start, end)
            parsed = parse_box_segments(payload)
        except Exception:
            parsed = None
        if generation != self._card_gen:
            return
        if parsed is None:
            parsed = SegmentList((), False)
        self._pending = (generation, parsed)

    def _sort_days(self) -> None:
        """Find the days and motions again; keep the day and zoom shown
        when that day still has footage."""
        self._marks = tuple(
            sorted(
                motion_intervals(self._clips, self._segments)
                + local_motion(self._clips, self._local_spans),
                key=lambda mark: mark.start,
            )
        )
        self._days = footage_days(self._clips)
        self.day_box.configure(
            values=[day_label(day, self._clips, self._marks) for day in self._days]
        )
        if not self._days:
            self._day_at = None
            self.day.set("")
            self._list_motion()
            return
        if self._day_at in self._days:
            self.day_box.current(self._days.index(self._day_at))
            self._list_motion()
            return
        day = day_start(self._cursor)
        self._show_day(day if day in self._days else self._days[0], redraw=False)

    def _show_day(
        self, day: float, view: tuple[float, float] | None = None, redraw: bool = True
    ) -> None:
        self._day_at = day
        self._origin, self._span = view or (day, next_day(day) - day)
        self.day_box.current(self._days.index(day))
        self._list_motion()
        # A day chosen while a copy plays stays chosen.
        self._was_shown = self._cursor_shown()
        if redraw:
            self._redraw()

    def _list_motion(self) -> None:
        self.events.delete(0, "end")
        day = self._day_at
        if day is None:
            self._listed = []
            self.events_title.set("Motion")
            return
        end = next_day(day)
        self._listed = [mark for mark in self._marks if day <= mark.start < end]
        for mark in self._listed:
            self.events.insert(
                "end",
                f"{datetime.fromtimestamp(mark.start):%H:%M:%S}   "
                f"{_length(mark.end - mark.start)}",
            )
        count = len(self._listed)
        self.events_title.set(
            f"Motion: {count} this day" if count else "No motion seen this day"
        )

    def _on_day(self, _event: object = None) -> None:
        index = self.day_box.current()
        if not 0 <= index < len(self._days):
            return
        self._show_day(self._days[index])
        self._to_day_start()

    def _step_day(self, way: int) -> None:
        """way -1: the day before; 1: the day after (the list is newest
        first)."""
        if self._day_at is None:
            return
        index = self._days.index(self._day_at) - way
        if not 0 <= index < len(self._days):
            self.status.set(
                "No earlier day with footage" if way < 0 else "No later day with footage"
            )
            return
        self._show_day(self._days[index])
        self._to_day_start()

    def _to_day_start(self) -> None:
        """When nothing plays, the cursor goes to the day's first copy."""
        if self._alive or self._day_at is None:
            return
        end = next_day(self._day_at)
        for clip in self._clips:
            if clip.end > self._day_at and clip.start < end:
                self._cursor = max(clip.start, self._day_at)
                break
        self._draw_now()
        if not self._hovering:
            self.when.set(self._now_text())

    def _zoom(self, factor: float, anchor: float | None = None) -> None:
        day = self._day_at
        if day is None:
            return
        if anchor is None:
            inside = self._origin <= self._cursor <= self._origin + self._span
            anchor = self._cursor if inside else self._origin + self._span / 2
        self._origin, self._span = view_zoom(
            self._origin, self._span, anchor, factor, day, next_day(day) - day
        )
        self._was_shown = self._cursor_shown()
        self._redraw()

    def _on_wheel(self, event: tk.Event) -> None:
        if self._day_at is None or not event.delta:
            return
        self._zoom(0.5 if event.delta > 0 else 2.0, self._moment_at(int(event.x)))

    def _whole_day(self) -> None:
        if self._day_at is not None:
            self._show_day(self._day_at)

    def _cursor_shown(self) -> bool:
        return self._origin <= self._cursor <= self._origin + self._span

    def _follow(self) -> None:
        """Keep the playing moment on the bar: the next day, or the
        zoomed range moved on."""
        day = self._day_at
        if day is None or self._origin <= self._cursor <= self._origin + self._span:
            return
        now_day = day_start(self._cursor)
        if now_day != day:
            if now_day not in self._days:
                return
            day = now_day
        length = next_day(day) - day
        span = min(self._span, length)
        start = min(max(self._cursor - span * 0.1, day), day + length - span)
        self._show_day(day, (start, span))

    def _play_at(self, moment: float) -> None:
        target = self._seek_target(moment)
        if target is None:
            self.status.set(self._status_line())
            return
        self._play(*target)

    def _skip(self, seconds: float) -> None:
        if not self._clips:
            return
        if self._alive:
            if self._run.is_set():
                self._advance(time.monotonic())
            self._play_at(max(0.0, self._cursor + seconds))
            return
        self._cursor += seconds
        self._follow()
        self._draw_now()
        if not self._hovering:
            self.when.set(self._now_text())

    def _play_motion(self, mark: Mark) -> None:
        day = day_start(mark.start)
        if day != self._day_at and day in self._days:
            self._show_day(day)
        if not self._origin <= mark.start <= self._origin + self._span:
            self._show_day(self._day_at)
        if mark in self._listed:
            index = self._listed.index(mark)
            self.events.selection_clear(0, "end")
            self.events.selection_set(index)
            self.events.see(index)
        self._play_at(mark.start - MOTION_LEAD_S)
        if self._alive:
            self.status.set(f"Motion at {_stamp(mark.start)}")

    def _on_event(self, _event: object = None) -> None:
        chosen = self.events.curselection()
        if chosen and chosen[0] < len(self._listed):
            self._play_motion(self._listed[chosen[0]])

    def _jump_motion(self, way: int) -> None:
        """The motion before or after the cursor, on any day."""
        if self._run.is_set():
            self._advance(time.monotonic())
        cursor = self._cursor
        if way > 0:
            found = [m for m in self._marks if m.start > cursor + MOTION_LEAD_S + 1]
            mark = found[0] if found else None
        else:
            found = [m for m in self._marks if m.start < cursor - MOTION_LEAD_S - 1]
            mark = found[-1] if found else None
        if mark is None:
            if not self._marks:
                self.status.set("No motion seen in this footage")
            else:
                self.status.set("No later motion" if way > 0 else "No earlier motion")
            return
        self._play_motion(mark)

    def _redraw(self) -> None:
        self.bar.delete("all")
        if not self._clips:
            self.showing.set("")
            return
        origin = self._origin
        span = self._span if self._span > 0 else 1.0
        width = self._bar_width()
        for piece in bar_pieces(self._clips, self._marks, width, origin, span):
            self.bar.create_rectangle(
                piece.x,
                TRACK_TOP,
                piece.x + piece.width,
                TRACK_BOTTOM,
                fill=piece.color,
                outline="",
                tags=(piece.kind,),
            )
        for x, label in bar_ticks(origin, span, width):
            self.bar.create_line(
                x, TRACK_BOTTOM, x, TRACK_BOTTOM + 5, fill=TICK_COLOR, tags=("tick",)
            )
            self.bar.create_text(
                min(max(x, 16), width - 16),
                TRACK_BOTTOM + 12,
                text=label,
                fill=TICK_COLOR,
                font=("Segoe UI", 8),
                tags=("tick",),
            )
        start = datetime.fromtimestamp(origin).strftime("%H:%M")
        end = datetime.fromtimestamp(origin + span).strftime("%H:%M")
        if self._day_at is not None and origin + span >= next_day(self._day_at):
            end = "24:00"
        self.showing.set(f"Bar shows {start} to {end}")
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
            TRACK_BOTTOM + 4,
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
            x, 0, x + 1, TRACK_BOTTOM + 4, fill="#d0d0d0", outline="", tags=("hover",)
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
            self._advance(time.monotonic())
            # Only when playback runs off the bar: a day or zoom the user
            # chose while it plays stays (#174 review).
            if self._was_shown and not self._cursor_shown():
                self._follow()
        self._was_shown = self._cursor_shown()
        self._sound_check()
        self._draw_now()
        if not self._hovering:
            self.when.set(self._now_text())
        self._arm_clock()

    def _stop_clock(self, event: tk.Event | None) -> None:
        if event is not None and event.widget is not self.window:
            return
        self._card_gen += 1
        self._cancel_card()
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

    def _advance(self, now: float) -> None:
        """Move the mark only while pictures are still arriving."""
        if not self._frame_at:
            return
        if now - self._frame_at >= PLAY_GAP_S:
            if self._play_started <= self._frame_at:
                self._play_base += self._frame_at - self._play_started
                self._cursor = self._play_base
            self._play_started = now
            return
        self._cursor = self._play_base + now - self._play_started

    def _pause(self) -> None:
        if self._run.is_set():
            self._advance(time.monotonic())
        self._run.clear()
        self.transport.set("Start")
        self.status.set("Paused")
        if not self._hovering:
            self.when.set(self._now_text())

    def _resume(self) -> None:
        now = time.monotonic()
        self._play_base = self._cursor
        self._play_started = now
        self._run.set()
        self.transport.set("Pause")
        if self._from_copy:
            self.status.set(PLAYING if self._frame_at else OPENING)
        else:
            self.status.set("Playing")

    def _start_at_cursor(self) -> None:
        target = self._seek_target(self._cursor)
        if target is None:
            self.status.set(self._status_line())
            return
        clip, offset = target
        cursor = self._cursor
        self._play(clip, offset)
        if self._alive and clip.start > cursor + 1:
            # The cursor was in a gap: say which recording plays (#157).
            self.status.set(
                f"Playing from {_stamp(clip.start)}, the next recording on this PC."
            )

    def _seek_target(self, moment: float) -> tuple[Clip, float] | None:
        found: tuple[Clip, float] | None = None
        for clip in self._clips:
            end = clip.end if clip.end >= clip.start else clip.start
            if clip.start <= moment <= end:
                found = (clip, max(0.0, moment - clip.start))
        if found is not None:
            return found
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
        width = self._bar_width()
        moment = self._origin + (event.x / width) * self._span
        chosen: Clip | None = None
        offset = 0.0
        for clip in self._clips:
            if clip.start <= moment <= clip.end:
                chosen = clip
                offset = max(0.0, moment - clip.start)
        if chosen is None:
            # A short clip is drawn wider than its time: a click on what
            # is drawn plays it (#157).
            for clip in self._clips:
                if not _in_view(clip.start, clip.end, self._origin, self._span):
                    continue
                piece = _span_piece(
                    clip.start, clip.end, self._origin, self._span, width, "file", ""
                )
                if piece.x <= event.x < piece.x + piece.width:
                    # By time the click is past this clip: play it from
                    # its start, not its last frame (#161 review).
                    chosen = clip
                    offset = 0.0
        if chosen is not None:
            self._play(chosen, offset)
            return
        if self._alive:
            self.status.set("No recording in that gap. Still playing.")
            return
        self.status.set("No recording in that gap.")
        self._cursor = moment

    def _stop_audio(self) -> None:
        with self._lock:
            audio = self._audio
            self._audio = None
        if audio is not None:
            audio.stop()

    def _play(self, clip: Clip, offset: float) -> None:
        if isinstance(offset, bool) or not isinstance(offset, (int, float)):
            offset = 0.0
        if offset < 0:
            offset = 0.0
        moment = clip.start + float(offset)
        cover = local_at(local_clips(self.folder), moment)
        self._play_gen += 1
        generation = self._play_gen
        self._sound_note = ""
        self.sound.set(self._sound_text())
        self._frame_at = 0.0
        with self._lock:
            previous = self._player
            self._player = None
        self._stop_audio()
        if previous is not None:
            stop_player(previous)
        if cover is None:
            self._alive = False
            self._from_copy = False
            self._run.clear()
            self.transport.set("Start")
            self.status.set(
                "No copy of that time on this PC. "
                "The card sends no picture."
            )
            return
        saved, seek = cover
        ffmpeg = self._ffmpeg_lookup()
        if ffmpeg is None:
            self._alive = False
            self._from_copy = False
            self._run.clear()
            self.transport.set("Start")
            self.status.set("ffmpeg not found: install it or add it to PATH")
            return
        pipe = f"\\\\.\\pipe\\mipc-replay-{os.getpid()}-{generation}"
        # The last clip's motion and picture do not belong to this one.
        self.motion.set("Sampled still")
        try:
            self._sound_note = "" if _file_has_audio(saved.path) else "none in this clip"
            self.sound.set(self._sound_text())
            command = file_command(
                ffmpeg, saved.path, self.folder, seek, pipe
            )
        except (OSError, ValueError, tk.TclError) as exc:
            self._alive = False
            self._from_copy = False
            self._run.clear()
            self.transport.set("Start")
            self.status.set(
                f"Cannot read {saved.path.name}"
                if isinstance(exc, OSError)
                else "Playback stopped"
            )
            return
        self._start_file(generation, command, moment, pipe)

    def _start_file(
        self,
        generation: int,
        command: list[str],
        moment: float,
        pipe: str = "",
    ) -> None:
        if generation != self._play_gen:
            return
        self._from_copy = True
        self._alive = True
        self._cursor = moment
        self._play_base = moment
        self._play_started = time.monotonic()
        self._frame_at = 0.0
        self._run.set()
        self.transport.set("Pause")
        # Playing once the first picture is drawn (#157).
        self.status.set(OPENING)
        self._motion.reset()
        threading.Thread(
            target=self._play_loop,
            args=(generation, None, "", pipe, command),
            daemon=True,
        ).start()

    def _wait_play(
        self, generation: int, clip: Clip, ffmpeg: str, seconds: float
    ) -> None:
        # The camera accepts one reader. Wait on the status line only.
        deadline = time.monotonic() + seconds

        def step() -> None:
            if generation != self._play_gen:
                return
            if time.monotonic() < deadline:
                try:
                    self.window.after(100, step)
                except tk.TclError:
                    return
                return
            self._start_card(generation, clip, ffmpeg)

        self.status.set("Starting...")
        try:
            self.window.after(100, step)
        except tk.TclError:
            return

    def _start_card(
        self, generation: int, clip: Clip, ffmpeg: str
    ) -> None:
        if generation != self._play_gen:
            return
        self._alive = True
        self._cursor = clip.start
        self._play_base = self._cursor
        self._play_started = time.monotonic()
        self._frame_at = 0.0
        self._run.set()
        self.transport.set("Pause")
        self.status.set("Playing")
        self._from_copy = False
        self._motion.reset()
        self.motion.set("Sampled still")
        pipe = f"\\\\.\\pipe\\mipc-replay-{os.getpid()}-{generation}"
        threading.Thread(
            target=self._play_loop,
            args=(generation, clip, ffmpeg, pipe),
            daemon=True,
        ).start()

    def _play_loop(
        self,
        generation: int,
        clip: Clip | None,
        ffmpeg: str,
        pipe: str,
        command: list[str] | None = None,
    ) -> None:
        player = None
        natural = False
        incomplete = False
        # ffmpeg's last error line, and how many pictures came (#157).
        last: list[str] = []
        shown = 0
        errors: threading.Thread | None = None
        found: dict[str, tuple[int, int]] = {}
        local = command is not None
        reader: threading.Thread | None = None
        audio: CardAudio | None = None
        if pipe:
            audio = CardAudio(pipe, lambda: self._level, self._run)
            audio.start()
        with self._lock:
            if generation != self._play_gen:
                if audio is not None:
                    audio.stop()
                return
            self._audio = audio
        try:
            card = command is None
            if command is None:
                if clip is None:
                    self._fail_later("Playback stopped", generation)
                    return
                command = self._card_command(
                    clip, ffmpeg, pipe, generation
                )
            if command is None or generation != self._play_gen:
                return
            if card:
                self._opened = True
            player = open_player(command)
            with self._lock:
                if generation != self._play_gen:
                    return
                self._player = player
            if player.stderr is None or player.stdout is None:
                incomplete = True
                return
            errors = threading.Thread(
                target=_watch_errors,
                args=(player.stderr, found, last),
                daemon=True,
            )
            errors.start()
            packets: queue.Queue[bytes | None] = queue.Queue(maxsize=64)

            def offer(item: bytes | None) -> None:
                while generation == self._play_gen:
                    try:
                        packets.put(item, timeout=0.2)
                        return
                    except queue.Full:
                        continue

            def prime() -> None:
                assert player.stdout is not None
                try:
                    while generation == self._play_gen:
                        chunk = player.stdout.read(65536)
                        if not chunk:
                            break
                        offer(chunk)
                except OSError:
                    pass
                offer(None)

            started = threading.Thread(target=prime, daemon=True)
            reader = started
            started.start()
            deadline = time.monotonic() + 4
            while "size" not in found and time.monotonic() < deadline:
                if generation != self._play_gen or player.poll() is not None:
                    break
                time.sleep(0.05)
            if "size" not in found and player.poll() is not None:
                # ffmpeg can exit before its stderr is read: a short copy,
                # or a busy PC. Its size line may still be in the pipe
                # (#190).
                errors.join(timeout=1)
            size = found.get("size")
            if size is None or generation != self._play_gen:
                if generation == self._play_gen and size is None:
                    incomplete = True
                return
            width, height = size
            need = frame_bytes(width, height)
            pending = bytearray()

            def take() -> bytes | None:
                while len(pending) < need:
                    try:
                        item = packets.get(timeout=0.2)
                    except queue.Empty:
                        if generation != self._play_gen:
                            return None
                        if (
                            player.poll() is not None
                            and not started.is_alive()
                        ):
                            return None
                        continue
                    if item is None:
                        return None
                    pending.extend(item)
                payload = bytes(pending[:need])
                del pending[:need]
                return payload

            while generation == self._play_gen:
                if not self._run.wait(0.2):
                    # Paused: a player that failed meanwhile is said now,
                    # not on resume (#157). A clean exit near the end
                    # leaves its last frames to play.
                    if player.poll() not in (None, 0):
                        self._fail_later(
                            "Playback stopped: ffmpeg ended while paused", generation
                        )
                        return
                    continue
                if generation != self._play_gen:
                    break
                payload = take()
                if payload is None:
                    natural = True
                    break
                shown += 1
                with self._lock:
                    if generation != self._play_gen:
                        break
                    self._latest = (generation, payload, width, height)
                    schedule = not self._paint_due
                    self._paint_due = True
                if not schedule:
                    continue
                self.window.after(0, lambda g=generation: self._paint(g))
        except Exception:
            natural = False
            incomplete = False
            if generation == self._play_gen:
                self._fail_later("Playback stopped", generation)
        finally:
            # A copy that ended with an error did not play to its end
            # (#157). At a natural end ffmpeg has exited, or exits now.
            code = None
            if natural and local and player is not None:
                try:
                    code = player.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    code = None
                # Every stderr line read before deciding (#164 review).
                if errors is not None:
                    errors.join(timeout=1)
            self._release_own(audio, player)
            if reader is not None:
                reader.join(timeout=1)
            alive = reader is not None and reader.is_alive()
            if (
                player is not None
                and player.stdout is not None
                and not alive
            ):
                drain(player.stdout)
            if incomplete and generation == self._play_gen:
                note = stopped(last) if local else "The card sent no picture"
                self._fail_later(note, generation)
            elif natural and generation == self._play_gen:
                if local and (code not in (None, 0) or (shown == 0 and last)):
                    # An error exit, or no picture with an error: not an
                    # end. No picture and no error is a start at the very
                    # end of the copy: nothing was left (#164 review).
                    self._fail_later(stopped(last), generation)
                elif local and "partial" in found:
                    self._fail_later(
                        "Playback stopped: the copy ends early (partial file)",
                        generation,
                    )
                else:
                    self._finish_later(generation)

    def _card_command(
        self, clip: Clip, ffmpeg: str, pipe: str, generation: int
    ) -> list[str] | None:
        if self.session is None or not hasattr(self.session, "replay_url"):
            self._fail_later("Connect first", generation)
            return None
        try:
            url = self.session.replay_url(clip.cid, clip.sid)
            return card_command(ffmpeg, url, pipe)
        except Exception:
            self._fail_later("Playback stopped", generation)
            return None

    def _fail_later(self, text: str, generation: int) -> None:
        try:
            self.window.after(
                0,
                lambda note=text, gen=generation: self._play_failed(
                    note, gen
                ),
            )
        except tk.TclError:
            return

    def _release_own(
        self,
        audio: CardAudio | None,
        player: subprocess.Popen[bytes] | None,
    ) -> None:
        """Stop this play only. A newer play keeps its sound and process."""
        if audio is not None:
            audio.stop()
        with self._lock:
            if self._audio is audio:
                self._audio = None
            if player is not None and self._player is player:
                self._player = None
        if player is not None:
            stop_player(player)

    def _play_failed(self, text: str, generation: int) -> None:
        if generation != self._play_gen:
            return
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
        # Start plays the clip again rather than its last frame (#157).
        for clip in self._clips:
            if clip.start <= self._cursor <= clip.end + PLAY_GAP_S:
                self._cursor = clip.start
                self._draw_now()
                break

    def _paint(self, _generation: int) -> None:
        with self._lock:
            item = self._latest
            self._latest = None
            self._paint_due = False
        if item is None:
            return
        got, payload, width, height = item
        if got != self._play_gen:
            return
        now = time.monotonic()
        if not self._frame_at:
            self._play_started = now
            if self.status.get() == OPENING:
                self.status.set(PLAYING)
        self._frame_at = now
        self._shown = (payload, width, height)
        self._draw_frame(payload, width, height)

    def _on_stage(self, event: tk.Event) -> None:
        if event.widget is not self.stage or self._shown is None:
            return
        if event.width < 64 or event.height < 64:
            return
        payload, width, height = self._shown
        self._draw_frame(payload, width, height)

    def _draw_frame(self, payload: bytes, width: int, height: int) -> None:
        try:
            from PIL import Image, ImageTk

            image = Image.frombytes("RGB", (width, height), payload)
            box = stage_box(
                self.stage.winfo_width(),
                self.stage.winfo_height(),
                self.window.winfo_width(),
                self.window.winfo_height(),
            )
            image.thumbnail(box, Image.BILINEAR)
            self._photo = ImageTk.PhotoImage(image)
            self.stage.delete("all")
            self.stage.create_image(
                box[0] // 2, box[1] // 2, image=self._photo
            )
            # With the size, the measure of #149, not the byte sample.
            percent = self._motion.read(payload, time.monotonic(), width, height)
            self.motion.set("Sampled " + motion_word(percent))
        except (tk.TclError, ValueError):
            return
