"""Decode the camera H.264 stream with ffmpeg.

CUDA device 0 is the first NVIDIA GPU. Audio stays out.
One decoded picture becomes one output frame.
"""

import functools
import heapq
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

if TYPE_CHECKING:
    from PIL.Image import Image as PilImage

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
        # ffmpeg's own decoder on the GPU: h264_cuvid kept 10 or 11 frames
        # (0.7 s) of this camera's stream, whose header does not say it has
        # no reordering; low_delay did not change that (#258).
        "-c:v",
        "h264",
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
        # One thread for the picture's conversion and output: ffmpeg's
        # threads there held 2 more frames (135 ms); so a frame is out
        # about 9 ms after it comes in (#258).
        "-filter_threads",
        "1",
        "-threads",
        "1",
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
    command: list[str],
    stdin: BinaryIO | int | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.Popen[bytes]:
    if stdin is None:
        stdin = subprocess.DEVNULL
    return subprocess.Popen(
        command,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_no_window(),
        env=env,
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


# Motion (#149) is measured on brightness averaged over MOTION_BLOCK
# pixel squares, which smooths the sensor and compression noise that
# made a still room read as motion, in 16-pixel cells. A cell counts
# when its brightness changes by MOTION_MARK percent or more.
MOTION_MARK = 4
MOTION_BLOCK = 8
# Motion needs this many counted cells. The clock overlay's changing
# digits, or one noisy cell, are fewer.
MOTION_CELLS = 3
# A change of the whole picture's brightness up to this factor is taken
# out before comparing: an exposure step, a cloud, a slight shadow. A
# larger change counts for the part beyond it.
MOTION_GAIN = 1.33
# Below this median brightness no gain is taken out (#151 review).
MOTION_GAIN_FLOOR = 16
# The changed-share measure for camera moves keeps its own mark (#135).
SHARE_MARK = 8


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
        picture: "PilImage | None" = None,
    ) -> int:
        """``picture``: the frame already made an image, if the caller has
        one; it saves turning the bytes into one again (#197)."""
        if self.reference is not None and now - self.ref_at > STALE_S:
            self.reset()
        percent, box = motion_peak(
            self.reference, frame, width, height, self.ignore, picture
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


# The last frames turned into blocks. A meter compares many frames with
# one reference: keeping two, the reference stays while each new frame
# takes the other place, so the reference is averaged once.
_blocks_cache: list[tuple[bytes, int, int, "PilImage"]] = []


def _blocks(
    frame: bytes, width: int, height: int, picture: "PilImage | None" = None
) -> "PilImage":
    """The frame's brightness averaged over MOTION_BLOCK squares."""
    for cached in _blocks_cache:
        if cached[0] is frame and cached[1:3] == (width, height):
            # Just used: it stays when the next frame comes in.
            _blocks_cache.remove(cached)
            _blocks_cache.append(cached)
            return cached[3]
    from PIL import Image

    if picture is None:
        picture = Image.frombytes("RGB", (width, height), frame)
    image = picture.convert("L")
    columns = width // MOTION_BLOCK
    rows = height // MOTION_BLOCK
    image = image.crop((0, 0, columns * MOTION_BLOCK, rows * MOTION_BLOCK))
    blocks = image.resize((columns, rows), Image.Resampling.BOX)
    # The entry used longest ago goes.
    _blocks_cache[:] = [*_blocks_cache[-1:], (frame, width, height, blocks)]
    return blocks


def motion_peak(
    previous: bytes | None,
    current: bytes,
    width: int,
    height: int,
    ignore: frozenset[tuple[int, int]] = frozenset(),
    picture: "PilImage | None" = None,
) -> tuple[int, tuple[int, int, int, int] | None]:
    """Motion percent and the box around the cells that changed.

    Motion is one connected group of at least MOTION_CELLS changed
    cells, spanning two cells each way: a clock digit, a row of digits
    rolling over, or noise in scattered cells is not (#149). The percent
    is the change that MOTION_CELLS cells of such groups reach. A cell
    whose center is in an ignored zone does not count.
    """
    if (
        previous is None
        or len(previous) != len(current)
        or width < 16
        or height < 16
        or len(current) != width * height * 3
    ):
        return motion_percent(previous, current), None
    from PIL import Image, ImageChops, ImageStat

    before = _blocks(previous, width, height)
    after = _blocks(current, width, height, picture)
    # The median, not the mean: a large thing that moved changes the
    # mean but leaves the median alone while it covers under half.
    # Under MOTION_GAIN_FLOOR the median is a few grey levels, and its
    # ratio says nothing: a dark picture is compared as it is.
    median_before = ImageStat.Stat(before).median[0]
    median_after = ImageStat.Stat(after).median[0]
    if min(median_before, median_after) < MOTION_GAIN_FLOOR:
        gain = 1.0
    else:
        gain = median_before / median_after
        gain = min(max(gain, 1 / MOTION_GAIN), MOTION_GAIN)
    # The darker frame is raised to the brighter one, capped at white:
    # a light clipped white in both stays equal, and an area an
    # exposure step lifts to white is raised to white too (#160 review).
    if gain >= 1:
        after = after.point(lambda value: min(255, round(value * gain)))
    else:
        before = before.point(lambda value: min(255, round(value / gain)))
    diff = ImageChops.difference(before, after)
    # Each cell is CELL / MOTION_BLOCK blocks square.
    per = 16 // MOTION_BLOCK
    columns = diff.width // per
    rows = diff.height // per
    cells = diff.crop((0, 0, columns * per, rows * per)).resize(
        (columns, rows), Image.Resampling.BOX
    ).tobytes()
    # Each cell's score, 0 to 100, by table: a loop over 3,600 cells in
    # Python cost a millisecond a frame (#197).
    scores = cells.translate(_PERCENT)
    if ignore:
        kept = bytearray(scores)
        for index in _ignored_cells(ignore, columns, rows, width, height):
            kept[index] = 0
        # An ignored cell scores 0: it can never be among the highest, so
        # the ranking is the same with or without it (#198 review).
        scores = bytes(kept)
    marked = {
        (index % columns, index // columns): score
        for index, score in enumerate(scores)
        if score >= MOTION_MARK
    }
    moving = _moving_cells(marked)
    if len(moving) < MOTION_CELLS:
        top = heapq.nlargest(MOTION_CELLS, scores)
        below = top[MOTION_CELLS - 1] if len(top) >= MOTION_CELLS else 0
        return min(below, MOTION_MARK - 1), None
    ranked = sorted((marked[cell] for cell in moving), reverse=True)
    columns_hit = [column for column, _row in moving]
    rows_hit = [row for _column, row in moving]
    return ranked[MOTION_CELLS - 1], (
        min(columns_hit) * 16,
        min(rows_hit) * 16,
        (max(columns_hit) + 1) * 16,
        (max(rows_hit) + 1) * 16,
    )


@functools.lru_cache(maxsize=4)
def _ignored_cells(
    ignore: frozenset[tuple[int, int]], columns: int, rows: int, width: int, height: int
) -> tuple[int, ...]:
    """The cells whose centres are in ignored zones, worked out once per
    zone set and picture size, not for every cell of every frame."""
    return tuple(
        row * columns + column
        for row in range(rows)
        for column in range(columns)
        if zone_at(column * 16 + 8, row * 16 + 8, width, height) in ignore
    )


# A cell's mean change 0 to 255 as a percent, for bytes.translate.
_PERCENT = bytes(value * 100 // 255 for value in range(256))


def _moving_cells(marked: dict[tuple[int, int], int]) -> list[tuple[int, int]]:
    """Cells of the connected groups (touching, corners too) that have
    MOTION_CELLS cells or more and span two cells each way."""
    left = set(marked)
    moving: list[tuple[int, int]] = []
    while left:
        group = [left.pop()]
        index = 0
        while index < len(group):
            column, row = group[index]
            index += 1
            for dc in (-1, 0, 1):
                for dr in (-1, 0, 1):
                    near = (column + dc, row + dr)
                    if near in left:
                        left.remove(near)
                        group.append(near)
        if len(group) < MOTION_CELLS:
            continue
        group_columns = {column for column, _row in group}
        group_rows = {row for _column, row in group}
        if len(group_columns) >= 2 and len(group_rows) >= 2:
            moving.extend(group)
    return moving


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
            if _cell_percent(previous, current, width, x0, y0, x1, y1) >= SHARE_MARK:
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
