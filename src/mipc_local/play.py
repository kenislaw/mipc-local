"""Decode the camera H.264 stream with ffmpeg when it is on PATH.

CUDA device 0 is the first NVIDIA GPU. Audio stays out.
One decoded picture becomes one output frame.
"""

import os
import re
import shutil
import subprocess
from collections.abc import Callable
from typing import BinaryIO
from urllib.parse import urlparse

from mipc_local.guard import LanOnlyError, assert_lan_host

CUDA_DEVICE = "0"
START_TIMEOUT_S = 4
MIN_EDGE = 16
MAX_EDGE = 4096
# The RTMP client waits 3000 ms unless this is set. One second still
# covers a short stall. Zero was not used: it reconnects and splits
# the copy. The picture size stays the camera's main stream.
RTMP_BUFFER_MS = "1000"


def find_ffmpeg(
    which: Callable[[str], str | None] = shutil.which,
) -> str | None:
    return which("ffmpeg")


def _host(url: str) -> None:
    host = urlparse(url).hostname
    if not host:
        raise LanOnlyError("Stream URL has no host")
    assert_lan_host(host)


def decode_command(ffmpeg: str, url: str) -> list[str]:
    _host(url)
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
        "-rtmp_buffer",
        RTMP_BUFFER_MS,
        "-i",
        url,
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


class MotionMeter:
    """Peak change against a frame held for half a second."""

    def __init__(self) -> None:
        self.reference: bytes | None = None
        self.ref_at = 0.0
        self.peak = 0
        self.peak_at = 0.0

    def reset(self) -> None:
        self.reference = None
        self.ref_at = 0.0
        self.peak = 0
        self.peak_at = 0.0

    def read(self, frame: bytes, now: float) -> int:
        percent = motion_percent(self.reference, frame)
        if self.reference is None or now - self.ref_at >= REFERENCE_S:
            self.reference = frame
            self.ref_at = now
        if percent > self.peak or now - self.peak_at >= PEAK_S:
            self.peak = percent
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
