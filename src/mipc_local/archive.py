"""Copy the one camera stream into files on this PC.

The camera has no upload. One ffmpeg reads the stream. A second ffmpeg
may decode that same output for Watch. It does not open the camera.
"""

import calendar
import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from mipc_local.config import SEGMENT_MINUTES
from mipc_local.guard import pin_stream
from mipc_local.play import READ_TIMEOUT_US, RTMP_BUFFER_MS

FOOTAGE = Path("D:/mipc-footage")
KEEP_DAYS = 30
RESERVE_BYTES = 20 * 1024 * 1024 * 1024
# Free space is measured on the whole drive, so other files can keep it
# under the reserve. The reserve pass then stops at the last day of
# footage instead of deleting every copy.
RESERVE_KEEPS_S = 24 * 60 * 60
# The header is written first, so a player can open the file while it
# is still recording. The picture bytes stay a copy of the camera.
SEGMENT_FLAGS = "movflags=+frag_keyframe+empty_moov+default_base_moof"
# A closed copy is rewritten with a real duration so a player can seek.
FASTSTART_FLAGS = "+faststart"
# Copies are named by their start in UTC, with a Z: in local time, the
# hour that repeats when clocks go back gave a copy the same name as one
# an hour older, and ffmpeg wrote over it (#186). Copies made before
# have local names and no Z; both are read.
_SEGMENT_NAME = re.compile(r"^\d{8}-\d{6}Z?\.mp4$")


def segment_seconds(minutes: int) -> int:
    if isinstance(minutes, bool) or minutes not in SEGMENT_MINUTES:
        raise ValueError(
            "File length must be 5, 15, 30, 45, or 60 minutes"
        )
    return minutes * 60


def segment_pattern(folder: Path) -> str:
    return (folder / "%Y%m%d-%H%M%SZ.mp4").as_posix()


def copy_env() -> dict[str, str]:
    """ffmpeg's environment for a copy: its strftime names in UTC."""
    return dict(os.environ, TZ="UTC0")


def recorded_at(name: str, now: float | None = None) -> float | None:
    """A copy's start, from its name: UTC with a Z, else local time."""
    if _SEGMENT_NAME.match(name) is None:
        return None
    try:
        parsed = time.strptime(name[:15], "%Y%m%d-%H%M%S")
        if name[15] == "Z":
            start = float(calendar.timegm(parsed))
        else:
            start = time.mktime(parsed)
    except (ValueError, OverflowError):
        return None
    # A name more than a day ahead came from a clock that ran ahead: as
    # good as no date, so the file time ages it (#187 review).
    if start > (time.time() if now is None else now) + 24 * 60 * 60:
        return None
    return start


def _in_time_order(path: Path) -> tuple[float, str]:
    # By start, not by name: a UTC name and a local one do not sort
    # together.
    start = recorded_at(path.name)
    return (start if start is not None else float("inf"), path.name)


def _host(url: str) -> str:
    return pin_stream(url)


def copy_command(
    ffmpeg: str, url: str, pattern: str, seconds: int
) -> list[str]:
    chosen = _host(url)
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
        "-rw_timeout",
        READ_TIMEOUT_US,
        "-rtmp_buffer",
        RTMP_BUFFER_MS,
        "-i",
        chosen,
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


def copy_pipe_command(
    ffmpeg: str, url: str, pattern: str, seconds: int
) -> list[str]:
    """Copy to files, and send the picture alone to a pipe for Watch.

    Two outputs, not one tee: a muxer with sound waits for sound before
    it writes a picture, and the camera's sound has gaps (#119). NUT
    marks where each packet ends, so the decoder need not wait for the
    next picture as it must with MPEG-TS.

    One process writes both, so when Watch's pipe fails the file copy
    stops with it. The viewer stops both when the decoder ends anyway,
    and Watch's retry starts the copy again (#125).
    """
    return copy_command(ffmpeg, url, pattern, seconds) + [
        "-map",
        "0:v",
        "-c",
        "copy",
        "-f",
        "nut",
        "pipe:1",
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
        # As play.decode_command: each frame out as it comes (#258).
        "-c:v",
        "h264",
        "-flags",
        "low_delay",
        "-f",
        "nut",
        "-i",
        "pipe:0",
        "-an",
        "-fps_mode",
        "passthrough",
        "-pix_fmt",
        "rgb24",
        "-filter_threads",
        "1",
        "-threads",
        "1",
        "-f",
        "rawvideo",
        "-",
    ]


def is_fragmented(path: Path) -> bool:
    """True when a top-level moof atom appears before mdat."""
    try:
        with path.open("rb") as handle:
            blob = handle.read(262144)
    except OSError:
        return False
    offset = 0
    limit = len(blob)
    while offset + 8 <= limit:
        size = int.from_bytes(blob[offset:offset + 4], "big")
        kind = blob[offset + 4:offset + 8]
        header = 8
        if size == 1 and offset + 16 <= limit:
            size = int.from_bytes(blob[offset + 8:offset + 16], "big")
            header = 16
        if kind == b"moof":
            return True
        if kind == b"mdat" or size < header:
            return False
        if size > limit - offset:
            return False
        offset += size
    return False


def finalize_command(ffmpeg: str, source: Path, dest: Path) -> list[str]:
    """Copy one closed file into a seekable mp4. No second encode."""
    if source.suffix.lower() != ".mp4" or dest.suffix.lower() != ".mp4":
        raise ValueError("Footage file must be mp4")
    return [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-y",
        "-i",
        str(source),
        "-map",
        "0",
        "-c",
        "copy",
        "-movflags",
        FASTSTART_FLAGS,
        str(dest),
    ]


def saved_copies(folder: Path) -> tuple[Path, ...]:
    """Dated mp4 copies of at least 1024 bytes, oldest recording first."""
    if not folder.is_dir():
        return ()
    found: list[Path] = []
    for path in folder.glob("*.mp4"):
        if _SEGMENT_NAME.match(path.name) is None:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size < 1024:
            continue
        found.append(path)
    found.sort(key=_in_time_order)
    return tuple(found)


def newest_segment(folder: Path) -> Path | None:
    """The dated file written most recently. None when the folder is empty."""
    newest: Path | None = None
    stamp = -1.0
    if not folder.is_dir():
        return None
    for path in folder.glob("*.mp4"):
        if _SEGMENT_NAME.match(path.name) is None:
            continue
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if modified >= stamp:
            stamp = modified
            newest = path
    return newest


def _run_finalize(command: list[str]) -> int:
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW
    completed = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        check=False,
    )
    return completed.returncode


def finalize_closed(
    folder: Path,
    ffmpeg: str,
    skip: Path | None = None,
    runner: Callable[[list[str]], int] | None = None,
    hold: set[tuple[str, int]] | None = None,
) -> int:
    """Rewrite closed fragmented copies. Leave the file still being written."""
    if not folder.is_dir():
        return 0
    run = _run_finalize if runner is None else runner
    done = 0
    for path in sorted(folder.glob("*.mp4")):
        if _SEGMENT_NAME.match(path.name) is None:
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size < 1024:
            continue
        if skip is not None and path.resolve() == skip.resolve():
            continue
        key = (str(path), size)
        if hold is not None and key in hold:
            continue
        if not is_fragmented(path):
            continue
        work = folder / ".finalize"
        try:
            work.mkdir(exist_ok=True)
        except OSError:
            return done
        dest = work / path.name
        try:
            code = run(finalize_command(ffmpeg, path, dest))
        except (OSError, ValueError):
            dest.unlink(missing_ok=True)
            if hold is not None:
                hold.add(key)
            continue
        if code != 0 or not dest.is_file() or is_fragmented(dest):
            dest.unlink(missing_ok=True)
            if hold is not None:
                hold.add(key)
            continue
        try:
            os.replace(dest, path)
        except OSError:
            dest.unlink(missing_ok=True)
            if hold is not None:
                hold.add(key)
            continue
        done += 1
    return done


def prepare_folder(folder: Path | None = None) -> Path:
    path = FOOTAGE if folder is None else folder
    path.mkdir(parents=True, exist_ok=True)
    return path


def _inside(folder: Path, path: Path) -> bool:
    try:
        path.resolve().relative_to(folder.resolve())
    except (OSError, ValueError):
        return False
    return path.is_file()


def _own_copies(folder: Path) -> list[tuple[float, Path]]:
    """Files this viewer wrote: dated names only, oldest first.

    The folder can be one the owner also uses, so any other mp4 in it
    is not footage of this camera and is never deleted.
    """
    found: list[tuple[float, Path]] = []
    for path in folder.glob("*.mp4"):
        if _SEGMENT_NAME.match(path.name) is None:
            continue
        if not _inside(folder, path):
            continue
        try:
            found.append((path.stat().st_mtime, path))
        except OSError:
            continue
    found.sort(key=lambda item: item[0])
    return found


def _recorded_at(path: Path, now: float | None = None) -> float | None:
    """Start time from the dated name.

    The modified time is not the recording time: finalize_closed
    rewrites each copy after it closes.
    """
    return recorded_at(path.name, now)


def prune(
    folder: Path,
    now: float | None = None,
    keep_days: int = KEEP_DAYS,
    reserve: int = RESERVE_BYTES,
    free_bytes: Callable[[Path], int] | None = None,
) -> int:
    moment = time.time() if now is None else now
    cutoff = moment - keep_days * 24 * 60 * 60
    removed = 0
    kept: list[Path] = []
    for modified, path in _own_copies(folder):
        # Aged by when it was recorded: a copy finalized late has a new
        # modified time and was kept 30 days from then (audit, #186).
        started = _recorded_at(path, moment)
        if (started if started is not None else modified) < cutoff:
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
    newest_kept = moment - RESERVE_KEEPS_S
    kept.sort(key=_in_time_order)
    while kept and free_bytes(folder) < reserve:
        started = _recorded_at(kept[0], moment)
        if started is None:
            # A dated-looking name with an impossible date was not made
            # by this viewer. Keep it, and go on with the others.
            kept.pop(0)
            continue
        if started >= newest_kept:
            break
        oldest = kept.pop(0)
        try:
            oldest.unlink()
        except OSError:
            break
        removed += 1
    return removed
