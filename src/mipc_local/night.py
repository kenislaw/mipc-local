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


# Set dark level: night vision goes on at the measured room's brightness
# plus DARK_MARGIN, and off again LEVEL_GAP above that.
DARK_MARGIN = 5
LEVEL_GAP = NIGHT_OFF - NIGHT_ON


def levels_from_dark(brightness: float) -> tuple[int, int]:
    """The on and off levels for a room measured as dark enough."""
    on = min(max(round(brightness) + DARK_MARGIN, 5), 200)
    return on, on + LEVEL_GAP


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
        self.look_since: float | None = None
        self.reason = ""

    def start(self, now: float) -> str:
        """Begin in colour, so the first decision is a measurement."""
        self.mode = "day"
        self.dark_since = None
        self.look_since = now
        self.reason = "checking the light"
        return "day"

    def sent(self, now: float) -> None:
        """The camera took the mode: time the look or the night from now."""
        if self.mode == "night":
            self.night_since = now
        elif self.look_since is not None:
            self.look_since = now

    def lost(self) -> None:
        """The mode was not sent: the next frame starts over."""
        self.mode = None

    def update(self, now: float, brightness: float) -> str | None:
        """The mode to send now, or None to keep the current one."""
        if self.mode == "night":
            if now - self.night_since >= PROBE_S:
                self.mode = "day"
                self.look_since = now
                self.reason = "checking the light"
                return "day"
            return None
        if self.mode != "day":
            return None
        if self.look_since is not None:
            if now - self.look_since < PROBE_LOOK_S:
                return None
            self.look_since = None
            if brightness >= self.off:
                self.reason = "the room is light"
                return None
            return self._night(now, "the room is dark")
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
        self.dark_since = None
        self.reason = reason
        return "night"
