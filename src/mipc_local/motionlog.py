"""Motion the app saw while Watch ran, kept beside the copies (#172).

The camera records all the time, so its own list marks no motion, and
a copy on this PC carries no marks at all. The app's motion meter does
see motion while Watch runs: each stretch of it is one line in
motion.txt in the footage folder, "start end peak", start and end in
seconds since 1970. Footage reads it back and draws it in orange.
"""

import os
from collections.abc import Callable
from pathlib import Path

from mipc_local.play import MOTION_MARK

MOTION_FILE = "motion.txt"
# Motion less than this many seconds apart is one stretch.
JOIN_S = 5.0
# Lines older than the oldest copy kept are dropped once the file grows.
KEEP_S = 31 * 24 * 60 * 60
PRUNE_BYTES = 256 * 1024
PRUNE_EVERY_S = 24 * 60 * 60


class MotionLog:
    """Join a meter's readings into stretches and append each one."""

    def __init__(self, folder: Callable[[], Path]) -> None:
        self._folder = folder
        self.start: float | None = None
        self.last = 0.0
        self.peak = 0
        # Old lines go at most once a day, not on every stretch (#174).
        self._pruned_at = 0.0

    def feed(self, percent: int, now: float, quiet: bool = False) -> None:
        """One reading at wall time now. Quiet: the camera is turning,
        so the change is its own move, not motion in the room."""
        if self.start is not None and now - self.last > JOIN_S:
            self.flush()
        if quiet or percent < MOTION_MARK:
            return
        if self.start is None:
            self.start = now
            self.peak = 0
        self.last = now
        self.peak = max(self.peak, int(percent))

    def flush(self) -> None:
        """Write the open stretch, if any."""
        start = self.start
        self.start = None
        if start is None:
            return
        try:
            folder = self._folder()
            if not folder.is_dir():
                return
            path = folder / MOTION_FILE
            with path.open("a", encoding="utf-8") as handle:
                handle.write(f"{start:.1f} {self.last:.1f} {self.peak}\n")
            if (
                path.stat().st_size > PRUNE_BYTES
                and self.last - self._pruned_at > PRUNE_EVERY_S
            ):
                self._pruned_at = self.last
                _prune(path, self.last - KEEP_S)
        except (OSError, ValueError):
            # A log edited into bytes that are not UTF-8 raises a
            # ValueError: it must not stop Watch or the window closing
            # (#188).
            return


def _prune(path: Path, oldest: float) -> None:
    kept = [
        line
        # A byte that is not UTF-8 spoils only its line, which _parse
        # drops: the rest is kept and the file is clean again (#189).
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
        if (span := _parse(line)) is not None and span[1] >= oldest
    ]
    # Written beside it, then swapped in: a crash part way through
    # leaves the old log, not an empty one.
    fresh = path.with_name(path.name + ".new")
    fresh.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
    os.replace(fresh, path)


def _parse(line: str) -> tuple[float, float, int] | None:
    parts = line.split()
    if len(parts) != 3:
        return None
    try:
        start, end, peak = float(parts[0]), float(parts[1]), int(parts[2])
    except ValueError:
        return None
    if not (0 < start <= end) or end - start > 24 * 60 * 60:
        return None
    return start, end, peak


def read_motion(folder: Path) -> tuple[tuple[float, float, int], ...]:
    """Every stretch in the folder's log, oldest first. Bad lines are
    skipped: the file is plain text a person may have edited."""
    try:
        text = (folder / MOTION_FILE).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ()
    found = [span for line in text.splitlines() if (span := _parse(line))]
    found.sort()
    return tuple(found)
