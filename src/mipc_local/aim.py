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
# Toward the corner: left and down, the way the Left and Down buttons
# move. A large step, as the motors stop at the corner anyway.
HOME_STEP = (-2 * STEP_X, -2 * STEP_Y)
# The corner is found by count, not by the picture: turned down, the
# camera looks at the floor or a desk, where a pan barely changes the
# view (#135). Enough steps reach the stop from anywhere.
BLIND_HOME_STEPS = 8
# A stored position farther than this is not a real one.
LIMIT = 100_000
# Calibration sweeps in small steps, so the stop is found to within one.
CAL_STEP = (40, 15)
# A sweep longer than this many steps found no stop: give up.
CAL_MAX_STEPS = 60
# Arrow moves the owner can pick, in steps (the vendor app sends 12 or 24).
MOVE_STEPS = (5, 10, 20, 40, 80)
DEFAULT_MOVE_STEP = 20


def _part(total: int, index: int, count: int) -> int:
    # Toward zero, so the last part ends exactly on the total.
    return int(total * index / count)


def home_steps(far: tuple[int, int] | None) -> int:
    """Corner steps that reach the stop from anywhere in the range."""
    if far is None:
        return BLIND_HOME_STEPS
    count = max(
        -(-far[0] // -HOME_STEP[0]),
        -(-far[1] // -HOME_STEP[1]),
    )
    # One more, as the range is known to within a step.
    return min(BLIND_HOME_STEPS, count + 1)


def steps_to(dx: int, dy: int) -> list[tuple[int, int]]:
    """Split a move into steps no larger than STEP_X by STEP_Y."""
    count = max(-(-abs(dx) // STEP_X), -(-abs(dy) // STEP_Y))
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
        # The far stops, once calibration has found them.
        self.far: tuple[int, int] | None = None

    def home(self) -> None:
        self.at = (0, 0)

    def lose(self) -> None:
        self.at = None

    def add(self, dx: int, dy: int) -> None:
        if self.at is None:
            return
        # The stops are hard: a move past one ends there.
        x = max(0, self.at[0] + dx)
        y = max(0, self.at[1] + dy)
        if self.far is not None:
            x = min(x, self.far[0])
            y = min(y, self.far[1])
        self.at = (x, y)
