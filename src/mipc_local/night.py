"""Night vision decided on this PC, from the picture (#145).

The camera's own Auto turns night vision on in a lit room (colour
brightness 110 to 124 on the owner's camera) and back off a minute
later, and night vision costs frame rate: 15 fps against 25 in colour.

In colour the picture's brightness shows the room's light, so night
vision goes on when it stays dark for a while. In night vision the
infrared lights the picture itself, so it says nothing of the room:
every PROBE_S the keeper turns night vision off for a moment, looks,
and turns it back on only when the room is still dark.
"""

# Brightness 0 to 255 of the colour picture. Under NIGHT_ON for
# DARK_S: night vision on. A look in colour at NIGHT_OFF or more: off.
# The gap between them keeps a dim room from switching back and forth.
NIGHT_ON = 45
NIGHT_OFF = 60
DARK_S = 30.0
PROBE_S = 600.0
# How long a look in colour lasts: the camera needs a moment to switch
# its filter and settle its exposure.
PROBE_LOOK_S = 4.0
# The look ends sooner once the colour picture has settled: the owner's
# camera needed about 2.3 s in a dark room (#195). Readings this far
# apart within STEADY_SPREAD levels are settled; none before LOOK_MIN_S.
LOOK_MIN_S = 1.5
STEADY_S = 1.0
STEADY_SPREAD = 2.0
# A room this much darker than the on level (a light turned off) turns
# night vision on after DARK_FAST_S, not DARK_S: half a minute of an
# almost black picture is half a minute nobody can see (#195). Long
# enough that a hand or a person close to the lens does not do it.
DARK_FAST_S = 8.0
# Something dark at the lens can do that too, so the first look after a
# fast switch comes after PROBE_FAST_S, not PROBE_S (#196 review).
PROBE_FAST_S = 60.0
# Readings further apart than this (checks skipped during a move) start
# the dark timers again: the room was not watched meanwhile.
GAP_S = 5.0
# After a switch the picture must change by SWITCH_CHANGE levels, then
# settle, at least SWITCH_MIN_S after the send. A switch that shows no
# change by SWITCH_NONE_S is taken as done: the picture lags the camera
# (about 0.3 s since #258, a second or more before), but not by that much.
SWITCH_MIN_S = 1.0
SWITCH_CHANGE = 5.0
SWITCH_NONE_S = 4.0


# Set dark level: night vision goes on at the measured room's brightness
# plus DARK_MARGIN, and off again LEVEL_GAP above that.
DARK_MARGIN = 5
LEVEL_GAP = NIGHT_OFF - NIGHT_ON


def levels_from_dark(brightness: float) -> tuple[int, int]:
    """The on and off levels for a room measured as dark enough."""
    on = min(max(round(brightness) + DARK_MARGIN, 5), 200)
    return on, on + LEVEL_GAP


def steady(samples: list[tuple[float, float]], now: float) -> bool:
    """Whether the readings of the last STEADY_S stayed within
    STEADY_SPREAD: the camera's exposure has settled."""
    if not samples or samples[0][0] > now - STEADY_S:
        return False
    recent = [value for at, value in samples if now - at <= STEADY_S]
    return len(recent) >= 2 and max(recent) - min(recent) <= STEADY_SPREAD


class SwitchSettle:
    """When the picture has taken a night vision switch (#195).

    The picture first changes (the filter, the infrared lights), then
    the exposure settles. Steady before any change is the camera not
    having switched yet, so it does not count.
    """

    def __init__(self, sent: float, before: float | None = None) -> None:
        # ``before``: the picture's brightness before the switch, when
        # known; otherwise the first reading after the send stands in.
        self.sent = sent
        self.first = before
        self.changed = False
        self.samples: list[tuple[float, float]] = []

    def feed(self, now: float, brightness: float) -> bool:
        if self.first is None:
            self.first = brightness
        elif abs(brightness - self.first) > SWITCH_CHANGE:
            self.changed = True
        self.samples.append((now, brightness))
        while len(self.samples) > 2 and self.samples[1][0] <= now - STEADY_S:
            self.samples.pop(0)
        if not self.changed:
            return now - self.sent >= SWITCH_NONE_S
        return now - self.sent >= SWITCH_MIN_S and steady(self.samples, now)


class NightKeeper:
    """Decides "day" or "night" from the picture's brightness over time."""

    def __init__(self, on: int = NIGHT_ON, off: int = NIGHT_OFF) -> None:
        # Under ``on`` for DARK_S: night vision on. A look at ``off`` or
        # more: off. Set dark level chooses them (#145).
        self.on = on
        self.off = off
        self.mode: str | None = None
        self.dark_since: float | None = None
        self.night_since = 0.0
        self.probe_after = PROBE_S
        self.look_since: float | None = None
        self.look: SwitchSettle | None = None
        self.very_dark_since: float | None = None
        self.seen_at: float | None = None
        self.reason = ""

    def start(self, now: float, brightness: float | None = None) -> str:
        """Begin in colour, so the first decision is a measurement.
        ``brightness``: the picture now, before the switch, if known."""
        self.mode = "day"
        self.dark_since = None
        self.very_dark_since = None
        self._look(now, brightness)
        return "day"

    def _look(self, now: float, before: float | None) -> None:
        self.look_since = now
        # The look waits for the colour picture itself: until it shows,
        # the picture is the old one, lagging the camera (#196 review).
        self.look = SwitchSettle(now, before)
        self.reason = "checking the light"

    def sent(self, now: float) -> None:
        """The camera took the mode: time the look or the night from now."""
        if self.mode == "night":
            self.night_since = now
        elif self.look_since is not None and self.look is not None:
            self.look_since = now
            self.look = SwitchSettle(now, self.look.first)

    def lost(self) -> None:
        """The mode was not sent: the next frame starts over."""
        self.mode = None
        self.look_since = None

    def update(self, now: float, brightness: float) -> str | None:
        """The mode to send now, or None to keep the current one."""
        if self.seen_at is not None and now - self.seen_at > GAP_S:
            self.dark_since = None
            self.very_dark_since = None
        self.seen_at = now
        if self.mode == "night":
            if now - self.night_since >= self.probe_after:
                self.mode = "day"
                # From this reading: an older one may be of another view,
                # before a Go, and the lagging new view would then read
                # as the switch (#196 review).
                self._look(now, brightness)
                return "day"
            return None
        if self.mode != "day":
            return None
        if self.look_since is not None and self.look is not None:
            looked = now - self.look_since
            took = self.look.feed(now, brightness)
            if looked < PROBE_LOOK_S and not (looked >= LOOK_MIN_S and took):
                return None
            self.look_since = None
            self.look = None
            if brightness >= self.off:
                self.reason = "the room is light"
                return None
            return self._night(now, "the room is dark")
        if brightness < self.on / 2:
            if self.very_dark_since is None:
                self.very_dark_since = now
            if now - self.very_dark_since >= DARK_FAST_S:
                answer = self._night(now, "the room went dark")
                self.probe_after = PROBE_FAST_S
                return answer
        else:
            self.very_dark_since = None
        if brightness < self.on:
            if self.dark_since is None:
                self.dark_since = now
            if now - self.dark_since >= DARK_S:
                return self._night(now, "the room went dark")
        else:
            self.dark_since = None
        return None

    def _night(self, now: float, reason: str) -> str:
        self.mode = "night"
        self.night_since = now
        self.probe_after = PROBE_S
        self.dark_since = None
        self.very_dark_since = None
        self.reason = reason
        return "night"
