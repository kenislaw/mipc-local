"""The shown picture moved ahead of the camera's own picture (#211).

The camera's turn reaches the PC about 0.18 s after a press is sent;
until #258 the decoder held the picture 0.7 s more. Either way the
window moves the picture it has at once, by the shift the press will
give, and takes that shift back as the camera's picture shows the turn.

The shift the camera's picture shows is measured, not timed: each live
thumbnail is matched against the picture at the press, along the path
the presses were sent on only. The lead therefore never waits for a
fixed lag, and never runs past what the camera did. A move that the
picture never shows (a stop, a lost picture) stops leading
``LEAD_MAX_S`` after it should have ended. A press the camera has not
answered yet is not given up: the camera holds a move unturned until it
answers, seconds late at times (#274, #292).

A press turns 0.8 to 1.3 times its guess, so the picture is also looked
for past the path's end. When the lead ends, what is left between the
shown picture and the camera's, short of the end or past it, is glided
out over ``GLIDE_S`` or longer, not jumped (#230).

While the camera's picture shows the turn, its frames are blurred and
match a few pixels off, which shook the shown picture. Those frames are
not shown: the window keeps the last still picture where the lead puts
it, and the next still one lands in the same place (#237). A held button
is different: the camera turns for as long as it is held, and a kept
picture slid on until its edge was 40 % of the window (#278). While held
(``steady``), frames are shown as they come. A held diagonal is led only
until its picture shows the turn: the camera turns its two axes unevenly,
and a lead along the sent path ran on and slid back (#284).
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass

from operator import mul

from PIL import Image, ImageChops

from mipc_local.vision import _best, _cost, subpixel

# After a move should have ended: the picture shows it by then, or never
# does. The camera's picture runs 0.2 to 0.4 s behind since #258, but the
# camera answers some requests 0.65 to 2 s late (#274).
LEAD_MAX_S = 2.5
# A press whose send is still out is waited for this long instead: the
# camera holds a move unturned until it answers, 4.48 s late seen (#292).
# Under the PC's 8 s request timeout, so a send that fails glides the lead
# out first rather than jumping back when it gives up (#293 review).
ANSWER_MOST_S = 6.0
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
# What the lead still adds when it ends is taken out this smoothly, not in
# one frame: the camera's picture rarely lands exactly where the press
# said (#230).
GLIDE_S = 0.35
# A longer glide takes this many thumbnail pixels a second on average, so
# a long held arrow's overshoot is not one lurch (#233 review).
GLIDE_RATE = 15.0
# How far past the path's end the picture is looked for: a part of all
# that was pressed since the lead began, and at least this many
# thumbnail pixels. A match there must be as clear as leaving the start:
# on a plain view, noise alone matches a little better further on.
PAST_PART = 0.4
PAST_LEAST = 1.5
# Never further than this: past it the shown picture moves on with the
# camera's own, so a long held arrow that turned on is not held back far
# behind it and then glided for seconds (#233 review).
PAST_MOST = 8.0
# A picture at the end must stay there this long before the lead ends:
# the first frame that shows the turn is often blurred part way (#230).
DONE_HOLD_S = 0.15
# A picture that differs from the one before, in most of its parts, by more
# than HOLD_COST times what still pictures do, plus HOLD_FLOOR, is still
# turning: it is blurred and matches up to 5 thumbnail pixels off, so it is
# not shown. The window keeps the last still picture, placed exactly, and
# holds pictures back for at most HOLD_MOST_S from the first one held,
# about half a second on screen: a 20-step turn shows in 4 to 6 frames
# (#237).
HOLD_COST = 2.0
HOLD_FLOOR = 1.0
HOLD_MOST_S = 0.45
# Of a 3 by 3 grid, this many parts must change: a turn changes most of
# the picture, something moving in the room a part of it (#238 review).
HOLD_SHARE = 5
# A press's picture shows its turn no sooner than this after the press
# starts, and no later than PICTURE_LAG_S after it ends. The camera's turn
# reaches the PC 0.15 to 0.27 s after the send, and since #258 the PC
# draws a frame about 70 ms after it arrives; before, the decoder held 11
# frames and the picture ran 1.0 to 1.4 s behind (moves.log first=; a lag
# of 1.8 s cut presses early at 1.6, #240). A turn arriving 0.19 s after
# the press is held from 0.15 (replay: A 10.8, B 7.2, C 6.0 px), from 0.2
# it is not (57-70 px, #270). The upper bound stays: the camera answers
# some requests 0.65 to 2 s late, and its picture then comes that much
# later. Pictures that change outside that are the room, not the turn, and
# are never held (#238 review); by the end a press that turned short has
# shown all it will (#235).
PICTURE_SOONEST_S = 0.15
PICTURE_LAG_S = 1.85
# A turning frame shown as it comes (a button held, or a turn longer than
# HOLD_MOST_S) shows at least what the motor turned this long before it: the
# camera's turn reaches the PC about 0.18 s after the send and is drawn
# about 0.03 to 0.07 s later. A press answered late is timed from its answer
# (answered). In a dark view no frame matched, and the lead grew on the
# motor's timing alone while the frames showed the same turn: to the cap
# (#286).
PICTURE_SURE_S = 0.3
# A held diagonal: the camera turned 105 of 125 pan steps sent but 68 of 125
# tilt, for about a second no tilt at all, and its pan ran ahead of the
# motor's timing. Its blurred frames of a plain view matched nowhere, the
# lead ran to the cap and slid back 17 steps (#284). So a held straight path
# whose smaller axis is at least this share of the larger leads only until
# its picture first shows the turn; from then on the camera's frames are
# shown as they come. Until then the picture is looked for anywhere between
# the path and either axis (a tilt at its end turns none), and how far along
# it is comes from the axis that went furthest.
OFF_PATH_LEAST = 0.2
# More pixels than this to try (a match takes about 20 us on the owner's
# PC): every other one, so a look stays well within a frame's time.
OFF_PATH_MOST = 400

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


def _cells(a: Image.Image, b: Image.Image) -> list[float]:
    """How much each part of a 3 by 3 grid changed from a to b: the mean
    difference there. A turn changes most parts; something moving in the
    room changes a few (#238 review)."""
    diff = ImageChops.difference(a, b)
    w, h = diff.size
    out = []
    for gy in range(3):
        for gx in range(3):
            box = (gx * w // 3, gy * h // 3, (gx + 1) * w // 3, (gy + 1) * h // 3)
            levels = diff.crop(box).histogram()
            out.append(sum(map(mul, range(256), levels)) / ((box[2] - box[0]) * (box[3] - box[1])))
    return out


class TurnTimer:
    """When the camera's picture turned during one move: the frames that
    changed from the one before as a turn does (the lead's own rule,
    #237). First to last, plus one frame, is the move's time stop to stop.
    The share meter overstated it: it compares against a frame held half a
    second, holds its peak, and is read every 0.2 s (#280)."""

    # Of the frames between the first and last turning one, at least this
    # share must turn: a plain view, where part of the turn shows nothing,
    # would cut the time short.
    LEAST_SHARE = 0.6
    # A turning frame changes at least this share of the most any frame of
    # the move changed: the picture sharpening after the stop changes a
    # little more than a still one, and counted 0.4 to 0.7 s too long. On
    # the stream of three Go moves this is within a frame of the truth.
    PEAK_SHARE = 0.25
    # Once the turn has shown and the move's last piece has gone out, this
    # many frames in a row that do not turn end it: a person or a light
    # change in the room before the settle would otherwise lengthen it. A
    # pause while pieces still go out (one answered late) is part of the
    # move's time, not its end (#281 review).
    STILL_AFTER = 4
    # The last piece's turn shows about this long after its send.
    SHOWS_S = 0.3

    def __init__(self) -> None:
        self._prev: Image.Image | None = None
        self._calm: float | None = None
        # (time, median change) of each frame that changed as a turn does.
        self.turned: list[tuple[float, float]] = []
        # Every frame fed: their mean gap is the stream's frame time, which
        # bunched arrivals do not change.
        self._fed: list[float] = []
        self._still = 0
        # Still frames count toward the end only from here: see sent_all.
        self._quiet_from = math.inf

    def sent_all(self, now: float) -> None:
        """The move's last piece went out at ``now``."""
        self._quiet_from = now + self.SHOWS_S

    def feed(self, live: Image.Image, now: float) -> None:
        if self._still >= self.STILL_AFTER:
            return
        if self._prev is not None:
            cells = _cells(self._prev, live)
            level = sorted(cells)[len(cells) // 2]
            if self._calm is not None and sum(
                cell > HOLD_COST * self._calm + HOLD_FLOOR for cell in cells
            ) >= HOLD_SHARE:
                self.turned.append((now, level))
                self._still = 0
            else:
                if self.turned and now >= self._quiet_from:
                    self._still += 1
                self._calm = level if self._calm is None else 0.8 * self._calm + 0.2 * level
        self._prev = live
        self._fed.append(now)

    def seconds(self) -> float | None:
        """The turn's time stop to stop, or None when it did not show well."""
        if not self.turned or len(self._fed) < 2:
            return None
        peak = max(level for _, level in self.turned)
        times = [now for now, level in self.turned if level >= self.PEAK_SHARE * peak]
        if len(times) < 3:
            return None
        frame = (self._fed[-1] - self._fed[0]) / (len(self._fed) - 1)
        turned = times[-1] - times[0]
        if frame <= 0 or len(times) < self.LEAST_SHARE * (turned / frame + 1):
            return None
        return turned + frame


def _ease(part: float) -> float:
    """0 to 1: gentle at both ends, so the shown picture starts from
    standing and stops without a jolt."""
    part = min(1.0, max(0.0, part))
    return part * part * (3 - 2 * part)


class Lead:
    """The shift, in thumbnail pixels, to move the shown picture by."""

    def __init__(self) -> None:
        # How many leads began: a press can end one and begin another
        # (#290 review).
        self.started = 0
        # Where the shown picture lay from the lead's first one when the
        # last lead ended, for the room (#288); None once taken.
        self.ended_shift: Shift | None = None
        self.clear()

    def clear(self) -> None:
        """Back to the camera's picture at once: no lead, no glide."""
        self.glide_from: Shift = (0.0, 0.0)
        self.glide_at = -math.inf
        self.glide_s = GLIDE_S
        self._forget()

    def _forget(self) -> None:
        self.moves: list[_Move] = []
        # The picture where the path starts.
        self.anchor: Image.Image | None = None
        self.live: Image.Image | None = None
        # How far along the path the camera's picture already is, and when
        # that last grew.
        self.seen = 0.0
        self.seen_at = 0.0
        # How far past the path's end the picture is, along the last move.
        self.past = 0.0
        # All that was pressed since the lead began, in thumbnail pixels.
        self.pressed = 0.0
        # Whether the picture has shown any of the turn since the lead began.
        self.shown = False
        # The last picture, how much one still picture differs from the
        # next, since when turning pictures are held back, and whether this
        # turn outlasted the hold (#237).
        self._prev: Image.Image | None = None
        self._calm: float | None = None
        self._held_from: float | None = None
        self._held_out = False
        # A button held down: no picture is held back until the lead ends
        # (#278).
        self.steady = False
        # How far the anchor lies from the picture the lead began with: a
        # rebase moves it on (#288).
        self._anchor_shift: Shift = (0.0, 0.0)
        # Whether a match, not the timing, has placed the picture (#290
        # review).
        self._matched = False
        # A held diagonal whose picture has shown the turn: the camera's own
        # frames are shown from then on, with no lead (#284).
        self._unled = False
        # How far along the path the lead showed before a press answered
        # late put its timing back (#287 review).
        self._shown_to = 0.0
        # The press whose send is still out: the camera holds a move
        # unturned until it answers (#274), so the lead neither ends it by
        # its timing nor takes it as turned meanwhile (#292).
        self._waiting: _Move | None = None

    def click(self, now: float) -> None:
        """A press that is not a held piece is about to go out: a held
        diagonal's lead with no lead left ends, so the press is led as a
        click is. Any other lead goes on as it was (#284 review)."""
        if self._unled:
            self._end(now)

    def active(self) -> bool:
        """Whether the shown picture is moved: leading or gliding."""
        return bool(self.moves) or self.glide_from != (0.0, 0.0)

    def leading(self) -> bool:
        """Whether a press's turn is still being looked for."""
        return bool(self.moves)

    def turning(self, now: float) -> bool:
        """Whether the shown picture still slides: the motor's turn by its
        speed, or a glide."""
        return self._sent(now) < self._total() - 1e-9 or now - self.glide_at < self.glide_s

    def _glide_now(self, now: float) -> Shift:
        if self.glide_from == (0.0, 0.0):
            return (0.0, 0.0)
        part = (now - self.glide_at) / self.glide_s
        if part >= 1 - 1e-9:
            self.glide_from = (0.0, 0.0)
            return (0.0, 0.0)
        keep = 1 - _ease(part)
        return (self.glide_from[0] * keep, self.glide_from[1] * keep)

    def shown_shift(self) -> Shift:
        """How far the picture shown lies from the one the lead began
        with, as the lead has it: the turn its picture showed (#288)."""
        if not self.moves:
            return (0.0, 0.0)
        here = self._beyond(self.seen + self.past)
        return (self._anchor_shift[0] + here[0], self._anchor_shift[1] + here[1])

    def _lead_now(self, now: float) -> Shift:
        if not self.moves:
            return (0.0, 0.0)
        if self._unled:
            return (0.0, 0.0)
        to = self._point(max(self._sent(now), self._shown_to))
        at = self._beyond(self.seen + self.past)
        return (to[0] - at[0], to[1] - at[1])

    def _beyond(self, length: float) -> Shift:
        """The point this far along the path, carried on past its end
        along the last move."""
        total = self._total()
        end = self._point(min(length, total))
        if length <= total:
            return end
        last = self.moves[-1]
        over = length - total
        return (end[0] + last.dx / last.size * over, end[1] + last.dy / last.size * over)

    def _end(self, now: float) -> None:
        """The lead is over: what it still adds is glided out (#230)."""
        self._fold(now, self._lead_now(now))
        # Measured only if a match placed the picture; else not known (the
        # timing's floor places it too, #290 review).
        self.ended_shift = self.shown_shift() if self._matched else None
        self._forget()

    def _fold(self, now: float, shift: Shift) -> None:
        """Add a shift the lead stops giving to the glide, so the shown
        picture does not jump: it slides back from there."""
        if math.hypot(*shift) <= 1e-9:
            return
        glide = self._glide_now(now)
        self.glide_from = (glide[0] + shift[0], glide[1] + shift[1])
        self.glide_at = now
        self.glide_s = max(GLIDE_S, math.hypot(*self.glide_from) / GLIDE_RATE)

    def press(
        self,
        start: float,
        seconds: float,
        shift: Shift,
        live: Image.Image | None,
        now: float | None = None,
        waiting: bool = False,
    ) -> None:
        """A move was sent: it turns from ``start`` for ``seconds``. The
        camera may still be busy: ``now`` is the time it was sent, when
        ``start`` is later. ``waiting``: its send is not back yet, until
        ``answered`` (#292)."""
        if math.hypot(*shift) <= 0:
            return
        if self._unled and self.moves:
            last = self.moves[-1]
            if abs(last.dx * shift[1] - last.dy * shift[0]) > 1e-6 * last.size * math.hypot(
                *shift
            ) or last.dx * shift[0] + last.dy * shift[1] <= 0:
                # Another way after a held diagonal no longer led: it gets
                # its own lead, not that one's none (#284).
                steady = self.steady
                self._end(start if now is None else now)
                self.steady = steady
        if self._held_from is not None or live is None:
            # The newest picture is one held back while it turns: the path
            # is measured from the last one shown (#237).
            live = self.live
        if self.moves and self.past > 0:
            at = start if now is None else now
            last = self.moves[-1]
            if self._sent(at) >= self._total() - 1e-9 and live is not None:
                # The motor is done and the picture is past the end: this
                # press starts from it, and what the last turned past its
                # guess is glided out, not dropped or carried along another
                # way (#233 review). The piece being pressed is still held,
                # however much of the path that cuts (#284 review).
                steady = self.steady
                self._rebase(live, at, self._total())
                self.steady = steady
            elif abs(last.dx * shift[1] - last.dy * shift[0]) <= 1e-6 * last.size * math.hypot(
                *shift
            ) and last.dx * shift[0] + last.dy * shift[1] > 0:
                # A held arrow, presses still queued: the picture past the
                # end is on this press's path already, so it counts as seen
                # there. A rebase would cut the queued presses (#233 review).
                total = self._total()
                self.seen = min(total + math.hypot(*shift), total + self.past)
                self.past = total + self.past - self.seen
            else:
                # Another way while the motor still turns: what is past the
                # end lies off this press's path. It is glided out, and the
                # path is kept (#236).
                before = self._lead_now(at)
                self.past = 0.0
                after = self._lead_now(at)
                self._fold(at, (before[0] - after[0], before[1] - after[1]))
        if not self.moves:
            if live is None:
                return
            self.anchor = live
            self.live = live
            self.seen = 0.0
            self.past = 0.0
            self.pressed = 0.0
            self.shown = False
            self.started += 1
        move = _Move(start, max(seconds, 1e-3), shift[0], shift[1])
        self.moves.append(move)
        self.pressed += math.hypot(*shift)
        if waiting:
            self._waiting = move

    def _total(self) -> float:
        return sum(move.left for move in self.moves)

    def _arriving(self, now: float) -> bool:
        """Whether a press's picture can be showing its turn now: not
        sooner than PICTURE_SOONEST_S after the first starts, nor later
        than PICTURE_LAG_S after the newest ends (#238 review)."""
        newest = self.moves[-1]
        return (
            self.moves[0].start + PICTURE_SOONEST_S
            <= now
            <= newest.start + newest.seconds + PICTURE_LAG_S + HOLD_MOST_S
        )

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

    def _way(self) -> Shift | None:
        """The path's one way, when every move goes that way and turns both
        axes, the smaller at least OFF_PATH_LEAST of the larger (#284)."""
        first = self.moves[0]
        ux, uy = first.dx / first.size, first.dy / first.size
        if min(abs(ux), abs(uy)) < OFF_PATH_LEAST * max(abs(ux), abs(uy)):
            return None
        for move in self.moves[1:]:
            if abs(move.dx / move.size - ux) + abs(move.dy / move.size - uy) > 1e-6:
                return None
        return ux, uy

    def _on_path(self, reach: float) -> Iterator[tuple[tuple[int, int], float]]:
        """The whole pixels along the path from where the picture was seen
        out to ``reach``, each with its length along the path."""
        tried: set[tuple[int, int]] = set()
        count = int((reach - self.seen) / LOOK_STEP) + 1
        for length in [self.seen + LOOK_STEP * i for i in range(count)] + [reach]:
            point = self._beyond(length)
            key = (round(point[0]), round(point[1]))
            if key not in tried:
                tried.add(key)
                yield key, length

    def _off_path(
        self, way: Shift, reach: float
    ) -> Iterator[tuple[tuple[int, int], float]]:
        """The whole pixels between a straight path and either axis, from
        where the picture was seen out to ``reach``, each with how far along
        the path it is by the axis that went furthest (#284)."""

        def span(u: float) -> range:
            end = reach * u
            return range(math.floor(min(0.0, end)), math.ceil(max(0.0, end)) + 1)

        ux, uy = way
        xs, ys = span(ux), span(uy)
        stride = 1 if len(xs) * len(ys) <= OFF_PATH_MOST else 2
        for y in ys[::stride]:
            for x in xs[::stride]:
                along = max(x / ux, y / uy)
                if self.seen - 1.0 <= along <= reach:
                    yield (x, y), along

    def answered(self, now: float, late: bool = True) -> None:
        """The waiting press's send came back at ``now`` (#292). ``late``:
        so late that the press turns from then, not from when it was sent:
        the camera holds a move unturned until it answers (#274). The shown
        picture keeps what the lead already showed until the turn timed from
        the answer passes it: it neither goes back nor runs on (#287
        review)."""
        move, self._waiting = self._waiting, None
        if not late or move is None or not any(m is move for m in self.moves):
            return
        if now <= move.start:
            return
        self._shown_to = max(self._shown_to, self._sent(now))
        move.start = now

    def _sent(self, now: float) -> float:
        """How far along the path the camera is, from the motor speed."""
        return sum(move.sent(now) for move in self.moves)

    def _wait_left(self) -> float:
        """What is left of the newest press while its send is still out:
        the camera has not turned it (#274, #292)."""
        move = self._waiting
        return move.left if move is not None and any(m is move for m in self.moves) else 0.0

    def _rebase(self, live: Image.Image, now: float, seen: float = 0.0) -> None:
        """The live picture becomes the anchor: the path it shows, at
        least ``seen`` of it, is cut. What that changes in the lead (a
        picture past the end, or short of it) is glided (#233 review)."""
        before = self._lead_now(now)
        # The live picture, the new anchor, lies where the lead has it.
        here = self._beyond(self.seen + self.past)
        self._anchor_shift = (self._anchor_shift[0] + here[0], self._anchor_shift[1] + here[1])
        self.seen = max(self.seen, seen)
        length = self.seen
        self._shown_to = max(0.0, self._shown_to - length)
        for move in self.moves:
            part = min(move.left, length)
            move.cut += part
            length -= part
            if length <= 0:
                break
        self.moves = [move for move in self.moves if move.left > 1e-6]
        self.anchor = live
        self.seen = 0.0
        # seen_at stays: when the picture last moved on, for the stop check.
        self.past = 0.0
        after = self._lead_now(now)
        self._fold(now, (before[0] - after[0], before[1] - after[1]))
        if not self.moves:
            # The picture shows all of it: the lead is over, and a held
            # diagonal's no lead with it (#284 review).
            self._forget()

    def ahead(self, now: float) -> Shift:
        """The shift to add to the shown picture now."""
        while self.moves:
            first = self.moves[0]
            # A press whose send is still out is waited for longer: the
            # camera turns it once it answers (#292).
            most = ANSWER_MOST_S if first is self._waiting else LEAD_MAX_S
            if now <= first.start + first.seconds + most:
                break
            # The picture never showed this move: stop leading it.
            if len(self.moves) == 1 or self.live is None:
                self._end(now)
                break
            self._rebase(self.live, now, first.left)
        lead = self._lead_now(now)
        glide = self._glide_now(now)
        return (lead[0] + glide[0], lead[1] + glide[1])

    def look(self, live: Image.Image, now: float) -> bool:
        """Measure how far along the path the camera's picture is. False
        while the camera's own picture is still turning: such a picture is
        blurred and cannot be placed to a pixel, so the window keeps the
        last still one, which the lead places exactly."""
        if not self.moves or self.anchor is None:
            self.live = live
            return True
        cells = _cells(self._prev, live) if self._prev is not None else None
        self._prev = live
        moving = False
        if cells is not None:
            if self._calm is not None and self._arriving(now):
                bar = HOLD_COST * self._calm + HOLD_FLOOR
                moving = sum(cell > bar for cell in cells) >= HOLD_SHARE
            if not moving:
                level = sorted(cells)[len(cells) // 2]
                self._calm = level if self._calm is None else 0.8 * self._calm + 0.2 * level
        if not moving:
            self._held_out = False
        elif not self._held_out and not self.steady:
            if self._held_from is None:
                self._held_from = now
            if now - self._held_from < HOLD_MOST_S:
                return False
            # Turning for longer than a hold: shown as it comes, not one
            # picture each HOLD_MOST_S.
            self._held_out = True
        # The first still picture after a hold: the picture surely moved,
        # so a match needs no margin to count (#238 review).
        after_hold = self._held_from is not None and not moving
        self._held_from = None
        # The picture shown last: frames held back since were never shown
        # (#284 review).
        previous = self.live
        self.live = live
        total = self._total()
        # A held diagonal not yet shown: looked for off the path too (#284).
        way = self._way() if self.steady and not self._unled else None
        if way is not None and now < self.moves[0].start + PICTURE_SOONEST_S and self.seen + self.past <= 0:
            # Too soon to show this turn: what the picture shows, a Go's
            # last piece say, is where the turn starts from (#284 review).
            self.anchor = live
        here = self._beyond(self.seen + self.past)
        still = _cost(self.anchor, live, round(here[0]), round(here[1]))
        best: tuple[float, tuple[int, int], float] | None = None
        out: tuple[float, tuple[int, int], float] | None = None
        reach = total + min(PAST_MOST, max(PAST_LEAST, PAST_PART * self.pressed))
        for key, length in self._on_path(reach) if way is None else self._off_path(way, reach):
            cost = _cost(self.anchor, live, *key)
            if cost is None:
                continue
            if length > total + 1e-9:
                if out is None or cost < out[0]:
                    out = (cost, key, length)
            elif best is None or cost < best[0]:
                best = (cost, key, length)
        # Past the end takes a clear match against the path itself: on a
        # plain view, noise alone matches a little better further on
        # (#233 review).
        margin = 1.0 if after_hold else LOOK_BETTER
        if out is not None and (best is None or out[0] <= best[0] * margin):
            best = out
        # Leaving the start takes a clear match: noise on a still picture
        # must not end the lead. Once the turn shows, a pixel further
        # along on a plain view is only a little better (#211 replay).
        need = still * margin if self.seen <= 0 else still
        if best is not None and still is not None and best[0] <= need:
            fine = subpixel(self.anchor, live, *best[1]) or best[1]
            # Only forward: the camera does not turn back along the path.
            further = self._nearest(*fine)
            past = 0.0
            if way is not None:
                along = max(fine[0] / way[0], fine[1] / way[1])
                further = min(max(along, 0.0), total)
                if best[2] > total + 1e-9:
                    past = min(max(0.0, along - total), reach - total)
            elif further >= total - 1e-9 and best[2] > total + 1e-9:
                last = self.moves[-1]
                end = self._point(total)
                past = (
                    (fine[0] - end[0]) * last.dx + (fine[1] - end[1]) * last.dy
                ) / last.size
                past = min(max(0.0, past), reach - total)
            if further + past > self.seen + self.past + 0.1:
                # What the lead adds now, before this picture: at a held
                # diagonal's first show it is glided out as it is, not
                # measured to a match that may be off (#284 review).
                shown = self._lead_now(now)
                # Clearly better than where it was: a match, not noise (#290
                # review).
                if best[0] <= still * LOOK_BETTER:
                    self._matched = True
                self.seen = further
                self.past = past
                self.seen_at = now
                self.shown = True
                if way is not None:
                    # What the lead adds is glided out: the camera's frames
                    # are shown as they come from here on (#284). Less the
                    # move from the picture shown last to this one, matched
                    # between the two: the shown view stays where it was,
                    # whether the turn came in one frame or over many
                    # blurred ones (#284 review).
                    moved = fine
                    if previous is not None:

                        def span(v: float) -> range:
                            return range(math.floor(min(0.0, v)) - 1, math.ceil(max(0.0, v)) + 2)

                        near = _best(previous, live, span(fine[0]), span(fine[1]))
                        if near is not None:
                            moved = (near[0], near[1])
                    self._fold(now, (shown[0] - moved[0], shown[1] - moved[1]))
                    self._unled = True
        # Here a turning frame is shown as it comes: held back ones returned.
        if moving and not self._unled:
            if way is not None:
                # A held diagonal's first turning frame ends its lead,
                # matched or not: in a dark view none matches (#286).
                self._fold(now, self._lead_now(now))
                self._unled = True
            else:
                # Any other: this frame shows at least what the motor turned
                # PICTURE_SURE_S ago. Taken at each turning frame, it moves
                # on about a frame's turn at a time (#286).
                # Not the press whose send is still out: the camera holds it
                # unturned until it answers (#289, #292).
                floor = min(total - self._wait_left(), self._sent(now - PICTURE_SURE_S))
                if floor > self.seen + self.past + 0.1:
                    self.seen = floor
                    self.past = 0.0
                    self.seen_at = now
                    self.shown = True
        first = self.moves[0]
        sent = self._sent(now)
        # The picture of the press being shown is due: once it showed the
        # turn and went no further, it shows all of that press, however
        # little of its move that is. Presses queued behind keep their
        # lead (#235). Not while its send is still out (#292).
        due = (
            self.shown
            and first is not self._waiting
            and now >= first.start + first.seconds + PICTURE_LAG_S
        )
        stopped = (
            # Half the move at least: a picture that has only begun to
            # show a long turn may match nothing for a moment. Of the move
            # being shown, not of all pressed: a queued press's picture
            # comes about 0.3 s after its motor is done. A held diagonal
            # no longer led ends once its picture stops (#284).
            (self.seen >= 0.5 * first.left or due or self._unled)
            and sent >= total - 1e-9
            and now - self.seen_at >= SEEN_HOLD_S
            # Past the search's reach, a picture still turning matches
            # nothing further: it has not stopped (#236).
            and not moving
        )
        # The picture shows the whole path: it ends as one move does, not
        # by the rebase that drops every move (#233 review).
        last = len(self.moves) == 1 or (self.seen >= total - DONE_PX and sent >= total - 1e-9)
        if stopped:
            # The camera turned less than sent: the picture is where it is.
            # A press queued behind shows later: its lead stays.
            if len(self.moves) == 1:
                self._end(now)
                return True
            self._rebase(live, now, first.left)
        elif self.seen >= first.left - DONE_PX and sent >= first.left - 1e-9:
            if last:
                if now - self.seen_at >= DONE_HOLD_S and not moving:
                    self._end(now)
                return True
            self._rebase(live, now, first.left)
        elif self.seen >= REACH_PX / 4 and math.hypot(*self._point(total)) > REACH_PX:
            # A long path: match the rest from here, while it overlaps.
            self._rebase(live, now)
        return True
