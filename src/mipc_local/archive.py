"""Copy the one camera stream into files on this PC.

The camera has no upload. One ffmpeg reads the stream. A second ffmpeg
may decode that same output for Watch. It does not open the camera.
"""

import shutil
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from mipc_local.config import SEGMENT_MINUTES
from mipc_local.guard import LanOnlyError, assert_lan_host

FOOTAGE = Path("D:/mipc-footage")
KEEP_DAYS = 30
RESERVE_BYTES = 20 * 1024 * 1024 * 1024
# The header is written first, so a player can open the file while it
# is still recording. The picture bytes stay a copy of the camera.
SEGMENT_FLAGS = "movflags=+frag_keyframe+empty_moov+default_base_moof"


def segment_seconds(minutes: int) -> int:
    if isinstance(minutes, bool) or minutes not in SEGMENT_MINUTES:
        raise ValueError(
            "File length must be 5, 15, 30, 45, or 60 minutes"
        )
    return minutes * 60


def segment_pattern(folder: Path) -> str:
    return (folder / "%Y%m%d-%H%M%S.mp4").as_posix()


def _host(url: str) -> None:
    host = urlparse(url).hostname
    if not host:
        raise LanOnlyError("Stream URL has no host")
    assert_lan_host(host)


def copy_command(
    ffmpeg: str, url: str, pattern: str, seconds: int
) -> list[str]:
    _host(url)
    segment_seconds(seconds // 60)
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-analyzeduration",
        "1000000",
        "-probesize",
        "32768",
        "-i",
        url,
        "-map",
        "0",
        "-c",
        "copy",
        "-f",
        "segment",
        "-segment_time",
        str(seconds),
        "-segment_format",
        "mp4",
        "-segment_format_options",
        SEGMENT_FLAGS,
        "-reset_timestamps",
        "1",
        "-strftime",
        "1",
        pattern,
    ]


def tee_spec(pattern: str, seconds: int) -> str:
    escaped = pattern.replace("\\", "/").replace(":", r"\:")
    return (
        "[f=segment:segment_time="
        + str(seconds)
        + ":segment_format=mp4:segment_format_options="
        + SEGMENT_FLAGS
        + ":reset_timestamps=1:strftime=1]"
        + escaped
        + "|[f=mpegts]pipe:1"
    )


def tee_command(
    ffmpeg: str, url: str, pattern: str, seconds: int
) -> list[str]:
    _host(url)
    segment_seconds(seconds // 60)
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-analyzeduration",
        "1000000",
        "-probesize",
        "32768",
        "-i",
        url,
        "-map",
        "0",
        "-c",
        "copy",
        "-f",
        "tee",
        tee_spec(pattern, seconds),
    ]


def decode_pipe_command(ffmpeg: str) -> list[str]:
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
        "0",
        "-c:v",
        "h264_cuvid",
        "-i",
        "pipe:0",
        "-an",
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "rgb24",
        "-f",
        "rawvideo",
        "-",
    ]


def prepare_folder(folder: Path | None = None) -> Path:
    path = FOOTAGE if folder is None else folder
    path.mkdir(parents=True, exist_ok=True)
    return path


def _inside(folder: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
    except ValueError:
        return False
    return path.is_file()


def prune(
    folder: Path,
    now: float | None = None,
    keep_days: int = KEEP_DAYS,
    reserve: int = RESERVE_BYTES,
    free_bytes: Callable[[Path], int] | None = None,
) -> int:
    moment = time.time() if now is None else now
    cutoff = moment - keep_days * 24 * 60 * 60
    files = [
        path
        for path in folder.glob("*.mp4")
        if _inside(folder, path)
    ]
    files.sort(key=lambda path: path.stat().st_mtime)
    removed = 0
    kept: list[Path] = []
    for path in files:
        if path.stat().st_mtime < cutoff:
            try:
                path.unlink()
            except OSError:
                kept.append(path)
                continue
            removed += 1
        else:
            kept.append(path)
    if free_bytes is None:
        free_bytes = lambda root: shutil.disk_usage(root).free
    while kept and free_bytes(folder) < reserve:
        oldest = kept.pop(0)
        try:
            oldest.unlink()
        except OSError:
            break
        removed += 1
    return removed
