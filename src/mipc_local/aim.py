"""Pan and tilt positions kept on this PC (#133).

This camera keeps no position of its own. Its patrol points read x 0,
y 0 whatever the view, and it refuses presets (#128). A move is a
relative step, so the viewer counts the steps it sends from a corner
it can find: turned far enough left and down, the motors stop there.

The vendor app sends about 155 x and 45 y for a swipe across the whole
picture, so one step here stays within what that app sends.
"""

STEP_X = 150
STEP_Y = 45
# After the bottom stop, raise the view this far before seeking the
# left stop: turned down, the camera looks at a desk, where a pan does
# not show (#135). Half the calibrated tilt range when it is known.
HOME_RAISE = 60
# A stored position farther than this is not a real one.
LIMIT = 100_000
# Calibration sweeps in small steps, so the stop is found to within one.
CAL_STEP = (40, 15)
# A sweep longer than this many steps found no stop: give up.
CAL_MAX_STEPS = 60
# Arrow moves the owner can pick, in steps: 5 to 80 in fives (the vendor
# app sends 12 or 24).
MOVE_STEPS = range(5, 81, 5)
DEFAULT_MOVE_STEP = 20


def _part(total: int, index: int, count: int) -> int:
    # Toward zero, so the last part ends exactly on the total.
    return int(total * index / count)


def steps_to(dx: int, dy: int) -> list[tuple[int, int]]:
    """Split a move into steps no larger than STEP_X by STEP_Y."""
    return split(dx, dy, max(-(-abs(dx) // STEP_X), -(-abs(dy) // STEP_Y)))


def split(dx: int, dy: int, count: int) -> list[tuple[int, int]]:
    """A move in ``count`` parts along its line, ending exactly on it."""
    steps: list[tuple[int, int]] = []
    done_x = done_y = 0
    for index in range(1, count + 1):
        x = _part(dx, index, count)
        y = _part(dy, index, count)
        steps.append((x - done_x, y - done_y))
        done_x, done_y = x, y
    return steps


class Aim:
    """Where the camera points, in steps from the corner, if known."""

    def __init__(self) -> None:
        self.at: tuple[int, int] | None = None
        # The far stops, once calibration has found them. A ball camera
        # has no top stop to find: tilt is None, counted up from the
        # bottom without a limit (#205).
        self.far: tuple[int, int | None] | None = None

    def home(self) -> None:
        self.at = (0, 0)

    def lose(self) -> None:
        self.at = None

    def reach(self, dx: int, dy: int) -> tuple[int, int]:
        """The part of a move the stops let through: all of it when where
        the camera points is not known."""
        if self.at is None:
            return dx, dy
        # The stops are hard: a move past one ends there.
        x = max(0, self.at[0] + dx)
        y = max(0, self.at[1] + dy)
        if self.far is not None:
            x = min(x, self.far[0])
            if self.far[1] is not None:
                y = min(y, self.far[1])
        return x - self.at[0], y - self.at[1]

    def add(self, dx: int, dy: int) -> None:
        if self.at is None:
            return
        moved = self.reach(dx, dy)
        self.at = (self.at[0] + moved[0], self.at[1] + moved[1])
