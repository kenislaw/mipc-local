"""Decode the camera H.264 stream with ffmpeg.

CUDA device 0 is the first NVIDIA GPU. Audio stays out.
One decoded picture becomes one output frame.
"""

import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from mipc_local.guard import pin_stream

CUDA_DEVICE = "0"
START_TIMEOUT_S = 4
MIN_EDGE = 16
MAX_EDGE = 4096
# The RTMP client waits 3000 ms unless this is set. A quarter second
# is the short wait. Zero was not used: it reconnects and splits the
# copy. The picture size stays the camera's main stream.
RTMP_BUFFER_MS = "250"
# A camera that loses power leaves the TCP connection open and silent.
# Without a read timeout ffmpeg waits forever and the picture freezes.
# Measured against a silent server: no option, still waiting after 25 s.
# A stall during the handshake ends after one timeout (5.2 s at 5 s); a
# stall mid-stream ends after about two (10.2 s at 5 s, 20.3 s at 10 s).
READ_TIMEOUT_US = "5000000"
# Off PATH on this PC. A missing file is skipped.
_KNOWN_FFMPEG = ("D:/Relocated/Tools/ffmpeg/bin/ffmpeg.exe",)


def find_ffmpeg(
    which: Callable[[str], str | None] = shutil.which,
    candidates: tuple[str, ...] | None = None,
) -> str | None:
    found = which("ffmpeg")
    if found:
        return found
    if candidates is None:
        candidates = _KNOWN_FFMPEG
    for path in candidates:
        if Path(path).is_file():
            return path
    return None


def _host(url: str) -> str:
    return pin_stream(url)


def decode_command(ffmpeg: str, url: str) -> list[str]:
    chosen = _host(url)
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "info",
        "-nostdin",
        "-analyzeduration",
        "1000000",
        "-probesize",
        "32768",
        "-hwaccel",
        "cuda",
        "-hwaccel_device",
        CUDA_DEVICE,
        "-c:v",
        "h264_cuvid",
        # The decoder holds 4 pictures unless told not to: 267 ms (#119).
        "-flags",
        "low_delay",
        "-rw_timeout",
        READ_TIMEOUT_US,
        "-rtmp_buffer",
        RTMP_BUFFER_MS,
        "-i",
        chosen,
        "-an",
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "-",
    ]


def parse_video_size(text: str) -> tuple[int, int] | None:
    match = re.search(r"Video:.*?(\d{2,4})x(\d{2,4})", text)
    if match is None:
        return None
    return parse_size(f"{match.group(1)},{match.group(2)}")


def parse_size(text: str) -> tuple[int, int] | None:
    lines = text.strip().splitlines()
    if not lines:
        return None
    parts = lines[-1].strip().replace("x", ",", 1).split(",")
    if len(parts) != 2:
        return None
    try:
        width = int(parts[0])
        height = int(parts[1])
    except ValueError:
        return None
    if width < MIN_EDGE or height < MIN_EDGE:
        return None
    if width > MAX_EDGE or height > MAX_EDGE:
        return None
    return width, height


def frame_bytes(width: int, height: int) -> int:
    size = parse_size(f"{width},{height}")
    if size is None:
        raise ValueError("bad frame size")
    return size[0] * size[1] * 3


def _no_window() -> int:
    if os.name != "nt":
        return 0
    return subprocess.CREATE_NO_WINDOW


def watch_stderr(
    stream: BinaryIO, found: dict[str, tuple[int, int]]
) -> None:
    """Read until the process closes stderr. Keep only the picture size."""
    for raw in iter(stream.readline, b""):
        if "size" in found:
            continue
        size = parse_video_size(raw.decode("utf-8", "replace"))
        if size is not None:
            found["size"] = size


def next_frame(
    pending: bytearray, stream: BinaryIO, size: int
) -> bytes | None:
    while len(pending) < size:
        chunk = stream.read(size - len(pending))
        if not chunk:
            return None
        pending.extend(chunk)
    payload = bytes(pending[:size])
    del pending[:size]
    return payload


def open_player(
    command: list[str], stdin: BinaryIO | int | None = None
) -> subprocess.Popen[bytes]:
    if stdin is None:
        stdin = subprocess.DEVNULL
    return subprocess.Popen(
        command,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_no_window(),
    )


def drain(stream: BinaryIO) -> None:
    """Read until close. Keep nothing, including a URL."""
    while stream.read(4096):
        pass


def terminate_player(player: subprocess.Popen[bytes]) -> None:
    if player.poll() is None:
        player.terminate()


def stop_player(player: subprocess.Popen[bytes]) -> None:
    terminate_player(player)
    try:
        player.wait(timeout=2)
    except subprocess.TimeoutExpired:
        player.kill()


def read_frame(stream: BinaryIO, size: int) -> bytes | None:
    chunks: list[bytes] = []
    left = size
    while left:
        part = stream.read(left)
        if not part:
            return None
        chunks.append(part)
        left -= len(part)
    return b"".join(chunks)


# Below this, sampled frame noise stays "still".
MOTION_MARK = 8


def motion_word(percent: int) -> str:
    """Still, or motion plus the sampled percent."""
    if percent < MOTION_MARK:
        return "still"
    return f"motion {percent}%"


# One frame at 15 fps barely moves. Compare with a frame this old.
REFERENCE_S = 0.5
PEAK_S = 1.0
# Frames refresh the reference every REFERENCE_S. One older than this
# means the picture stopped: a new stream, a stall, a paused playback.
# Light may have changed meanwhile, so the next frame starts afresh.
STALE_S = 5.0


ALERT_GAP_S = 30.0

# Motion zones split the picture into this grid at any picture size.
# A zone the owner marks is left out of the motion measure.
ZONE_COLUMNS = 32
ZONE_ROWS = 18


def zone_at(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """The (column, row) of the zone that holds picture pixel x, y."""
    column = x * ZONE_COLUMNS // max(width, 1)
    row = y * ZONE_ROWS // max(height, 1)
    return (
        min(max(column, 0), ZONE_COLUMNS - 1),
        min(max(row, 0), ZONE_ROWS - 1),
    )


class MotionAlert:
    """Say when motion reaches the box mark, at most once per gap."""

    def __init__(self, gap: float = ALERT_GAP_S) -> None:
        self.gap = gap
        self.fired_at: float | None = None

    def check(self, percent: int, now: float) -> bool:
        if percent < MOTION_MARK:
            return False
        if self.fired_at is not None and now - self.fired_at < self.gap:
            return False
        self.fired_at = now
        return True


class MotionMeter:
    """Peak change against a frame held for half a second."""

    def __init__(self) -> None:
        self.reference: bytes | None = None
        self.ref_at = 0.0
        self.peak = 0
        self.peak_at = 0.0
        self.box: tuple[int, int, int, int] | None = None
        # Zones whose change does not count. A reset keeps them.
        self.ignore: frozenset[tuple[int, int]] = frozenset()

    def reset(self) -> None:
        self.reference = None
        self.ref_at = 0.0
        self.peak = 0
        self.peak_at = 0.0
        self.box = None

    def read(
        self,
        frame: bytes,
        now: float,
        width: int = 0,
        height: int = 0,
    ) -> int:
        if self.reference is not None and now - self.ref_at > STALE_S:
            self.reset()
        percent, box = motion_peak(
            self.reference, frame, width, height, self.ignore
        )
        if self.reference is None or now - self.ref_at >= REFERENCE_S:
            self.reference = frame
            self.ref_at = now
        if percent > self.peak or now - self.peak_at >= PEAK_S:
            self.peak = percent
            self.peak_at = now
            if percent >= MOTION_MARK:
                self.box = box
            else:
                self.box = None
        return self.peak


def _cell_percent(
    previous: bytes,
    current: bytes,
    width: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
) -> int:
    total = 0
    count = 0
    y = y0
    while y < y1:
        x = x0
        row = y * width
        while x < x1:
            index = (row + x) * 3
            total += abs(current[index] - previous[index])
            total += abs(current[index + 1] - previous[index + 1])
            total += abs(current[index + 2] - previous[index + 2])
            count += 3
            x += 8
        y += 8
    if count == 0:
        return 0
    return min(100, (total * 100) // (count * 255))


def motion_peak(
    previous: bytes | None,
    current: bytes,
    width: int,
    height: int,
    ignore: frozenset[tuple[int, int]] = frozenset(),
) -> tuple[int, tuple[int, int, int, int] | None]:
    """Peak change in one 16-pixel cell, and the box around those cells.

    A cell whose center is in an ignored zone does not count.
    """
    if (
        previous is None
        or len(previous) != len(current)
        or width < 16
        or height < 16
        or len(current) != width * height * 3
    ):
        return motion_percent(previous, current), None
    peak = 0
    left = width
    top = height
    right = 0
    bottom = 0
    y0 = 0
    while y0 < height:
        y1 = min(height, y0 + 16)
        x0 = 0
        while x0 < width:
            x1 = min(width, x0 + 16)
            if ignore and zone_at(
                (x0 + x1) // 2, (y0 + y1) // 2, width, height
            ) in ignore:
                x0 = x1
                continue
            score = _cell_percent(
                previous, current, width, x0, y0, x1, y1
            )
            if score > peak:
                peak = score
            if score >= MOTION_MARK:
                left = min(left, x0)
                top = min(top, y0)
                right = max(right, x1)
                bottom = max(bottom, y1)
            x0 = x1
        y0 = y1
    if peak < MOTION_MARK or right <= left:
        return peak, None
    return peak, (left, top, right, bottom)


def changed_share(
    previous: bytes | None, current: bytes, width: int, height: int
) -> int:
    """Percent of 16-pixel cells that changed by the motion mark.

    A pan moves the whole picture. The camera's clock, or a person,
    changes only a few cells, however much each one changes (#135).
    """
    if (
        previous is None
        or len(previous) != len(current)
        or width < 16
        or height < 16
        or len(current) != width * height * 3
    ):
        return 0
    changed = 0
    cells = 0
    y0 = 0
    while y0 < height:
        y1 = min(height, y0 + 16)
        x0 = 0
        while x0 < width:
            x1 = min(width, x0 + 16)
            cells += 1
            if _cell_percent(previous, current, width, x0, y0, x1, y1) >= MOTION_MARK:
                changed += 1
            x0 = x1
        y0 = y1
    return (changed * 100) // max(cells, 1)


class ShareMeter:
    """Peak changed share against a frame held for half a second."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.reference: bytes | None = None
        self.ref_at = 0.0
        self.peak = 0
        self.peak_at = 0.0

    def read(self, frame: bytes, now: float, width: int, height: int) -> int:
        if self.reference is not None and now - self.ref_at > STALE_S:
            self.reset()
        share = changed_share(self.reference, frame, width, height)
        if self.reference is None or now - self.ref_at >= REFERENCE_S:
            self.reference = frame
            self.ref_at = now
        if share > self.peak or now - self.peak_at >= PEAK_S:
            self.peak = share
            self.peak_at = now
        return self.peak


def motion_percent(previous: bytes | None, current: bytes) -> int:
    """Share of sampled color that changed, from 0 to 100."""
    if (
        previous is None
        or len(previous) != len(current)
        or len(current) < 3
    ):
        return 0
    step = 96
    total = 0
    count = 0
    index = 0
    last = len(current) - 2
    while index < last:
        total += abs(current[index] - previous[index])
        total += abs(current[index + 1] - previous[index + 1])
        total += abs(current[index + 2] - previous[index + 2])
        count += 3
        index += step
    if count == 0:
        return 0
    return min(100, (total * 100) // (count * 255))
