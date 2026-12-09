"""The shown picture moved ahead of the camera's own picture (#211).

The camera's picture shows a press about 1.2 s after it is sent, and
the PC adds only about 0.2 s of that. So the window moves the picture
it has at once, by the shift the press will give, and takes that shift
back as the camera's picture shows the turn.

The shift the camera's picture shows is measured, not timed: each live
thumbnail is matched against the picture at the press, along the path
the presses were sent on only. The lead therefore never waits for a
fixed lag, and never runs past what the camera did. A move that the
picture never shows (a stop, a lost picture) stops leading
``LEAD_MAX_S`` after it should have ended.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from PIL import Image

from mipc_local.vision import _cost, subpixel

# After a move should have ended: the picture shows it by then, or never
# does. The camera's picture runs 1.0 to 1.4 s behind (moves.log first=).
LEAD_MAX_S = 2.5
# A point further along must match this much better than the point seen.
LOOK_BETTER = 0.9
# A move is seen when the picture is this close to its end, in thumbnail
# pixels: a whole-pixel match plus the sub-pixel step.
DONE_PX = 0.6
# The path is tried every half thumbnail pixel.
LOOK_STEP = 0.5
# Once the motor is done by its timing and the picture has shown part of
# the turn, a picture that goes no further for this long shows all of it:
# a press turns 0.8 to 1.3 times its steps, and a short one is otherwise
# held until LEAD_MAX_S (#212 review).
SEEN_HOLD_S = 0.5
# A path that reaches further than this from the anchor is matched from
# a newer anchor once the picture is part way: two thumbnails shifted
# much more no longer overlap enough to compare (vision.MIN_OVERLAP).
REACH_PX = 40.0

Shift = tuple[float, float]


@dataclass
class _Move:
    start: float
    seconds: float
    dx: float
    dy: float
    # The length the picture showed before the anchor was last moved.
    cut: float = 0.0

    @property
    def size(self) -> float:
        return math.hypot(self.dx, self.dy)

    @property
    def left(self) -> float:
        return self.size - self.cut

    def sent(self, now: float) -> float:
        """The length turned by now, past the cut."""
        done = self.size * min(1.0, max(0.0, (now - self.start) / self.seconds))
        return max(0.0, done - self.cut)


class Lead:
    """The shift, in thumbnail pixels, to move the shown picture by."""

    def __init__(self) -> None:
        self.clear()

    def clear(self) -> None:
        self.moves: list[_Move] = []
        # The picture where the path starts.
        self.anchor: Image.Image | None = None
        self.live: Image.Image | None = None
        # How far along the path the camera's picture already is, and when
        # that last grew.
        self.seen = 0.0
        self.seen_at = 0.0

    def active(self) -> bool:
        return bool(self.moves)

    def turning(self, now: float) -> bool:
        """Whether the motor is still turning the path, by its speed."""
        return self._sent(now) < self._total() - 1e-9

    def press(
        self,
        start: float,
        seconds: float,
        shift: Shift,
        live: Image.Image | None,
    ) -> None:
        """A move was sent: it turns from ``start`` for ``seconds``."""
        if math.hypot(*shift) <= 0:
            return
        if not self.moves:
            if live is None:
                return
            self.anchor = live
            self.live = live
            self.seen = 0.0
        self.moves.append(_Move(start, max(seconds, 1e-3), shift[0], shift[1]))

    def _total(self) -> float:
        return sum(move.left for move in self.moves)

    def _point(self, length: float) -> Shift:
        x = y = 0.0
        for move in self.moves:
            part = min(move.left, max(0.0, length))
            x += move.dx / move.size * part
            y += move.dy / move.size * part
            length -= part
            if length <= 0:
                break
        return x, y

    def _nearest(self, px: float, py: float) -> float:
        """How far along the path the point nearest (px, py) is."""
        best = (math.inf, 0.0)
        done = x = y = 0.0
        for move in self.moves:
            ux, uy = move.dx / move.size, move.dy / move.size
            part = max(0.0, min(move.left, (px - x) * ux + (py - y) * uy))
            off = math.hypot(x + ux * part - px, y + uy * part - py)
            if off < best[0]:
                best = (off, done + part)
            x += ux * move.left
            y += uy * move.left
            done += move.left
        return best[1]

    def _sent(self, now: float) -> float:
        """How far along the path the camera is, from the motor speed."""
        return sum(move.sent(now) for move in self.moves)

    def _rebase(self, live: Image.Image) -> None:
        """The live picture becomes the anchor: the path it shows is cut."""
        length = self.seen
        for move in self.moves:
            part = min(move.left, length)
            move.cut += part
            length -= part
            if length <= 0:
                break
        self.moves = [move for move in self.moves if move.left > 1e-6]
        self.anchor = live
        self.seen = 0.0
        self.seen_at = 0.0

    def ahead(self, now: float) -> Shift:
        """The shift to add to the shown picture now."""
        while self.moves:
            first = self.moves[0]
            if now <= first.start + first.seconds + LEAD_MAX_S:
                break
            # The picture never showed this move: stop leading it.
            if len(self.moves) == 1 or self.live is None:
                self.clear()
                break
            self.seen = max(self.seen, first.left)
            self._rebase(self.live)
        if not self.moves:
            return (0.0, 0.0)
        to = self._point(self._sent(now))
        at = self._point(self.seen)
        return (to[0] - at[0], to[1] - at[1])

    def look(self, live: Image.Image, now: float) -> None:
        """Measure how far along the path the camera's picture is."""
        self.live = live
        if not self.moves or self.anchor is None:
            return
        total = self._total()
        here = self._point(self.seen)
        still = _cost(self.anchor, live, round(here[0]), round(here[1]))
        best: tuple[float, tuple[int, int]] | None = None
        tried: set[tuple[int, int]] = set()
        count = int((total - self.seen) / LOOK_STEP) + 1
        for length in [self.seen + LOOK_STEP * i for i in range(count)] + [total]:
            point = self._point(length)
            key = (round(point[0]), round(point[1]))
            if key in tried:
                continue
            tried.add(key)
            cost = _cost(self.anchor, live, *key)
            if cost is not None and (best is None or cost < best[0]):
                best = (cost, key)
        # Leaving the start takes a clear match: noise on a still picture
        # must not end the lead. Once the turn shows, a pixel further
        # along on a plain view is only a little better (#211 replay).
        need = still * LOOK_BETTER if self.seen <= 0 else still
        if best is not None and still is not None and best[0] <= need:
            fine = subpixel(self.anchor, live, *best[1]) or best[1]
            # Only forward: the camera does not turn back along the path.
            further = self._nearest(*fine)
            if further > self.seen + 0.1:
                self.seen = further
                self.seen_at = now
        first = self.moves[0]
        stopped = (
            # Half the move at least: a picture that has only begun to
            # show a long turn may match nothing for a moment.
            self.seen >= 0.5 * first.left
            and not self.turning(now)
            and now - self.seen_at >= SEEN_HOLD_S
        )
        if stopped:
            # The camera turned less than sent: the picture is where it is.
            if len(self.moves) == 1:
                self.clear()
                return
            self.seen = max(self.seen, first.left)
            self._rebase(live)
        elif self.seen >= first.left - DONE_PX and self._sent(now) >= first.left - 1e-9:
            if len(self.moves) == 1:
                self.clear()
                return
            self.seen = max(self.seen, first.left)
            self._rebase(live)
        elif self.seen >= REACH_PX / 4 and math.hypot(*self._point(total)) > REACH_PX:
            # A long path: match the rest from here, while it overlaps.
            self._rebase(live)
