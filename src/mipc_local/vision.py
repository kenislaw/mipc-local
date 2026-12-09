"""How far the picture moved: small grayscale pictures compared (#140).

The camera tells nothing of where it points, but the picture does. A
pan or tilt shifts the whole view, so the shift between two pictures
is the move. Pillow only: the pictures are 96 by 54, and the search
is coarse, then fine.
"""

from operator import mul

from PIL import Image, ImageChops, ImageFilter, ImageOps

THUMB = (96, 54)
# Shifts searched, in thumbnail pixels: up to 58 % of the width, so a
# 40-step calibration sweep (about 51 px on the owner's camera) fits
# inside the search instead of reading as its edge (#171).
MAX_DX = 56
# 22 both ways after the coarse step (+2 on refine), so a 15-step tilt
# sweep (17-18 px on the owner's camera) is well inside it going up too.
# It reached -24 down but only 22 up before (#175).
MAX_DY = 22
_LEVELS = range(256)
# At least this share of the picture must overlap to compare.
MIN_OVERLAP = 0.4


def thumb(frame: bytes, width: int, height: int) -> Image.Image:
    """A small grayscale picture with stretched contrast."""
    picture = Image.frombytes("RGB", (width, height), frame)
    small = picture.convert("L").resize(THUMB, Image.BILINEAR)
    return ImageOps.autocontrast(small, cutoff=1)


def lead_thumb(frame: bytes, width: int, height: int) -> Image.Image:
    """The thumbnail with its slow brightness changes taken out: a bright
    area turning into view changes the camera's exposure, and the plain
    thumbnail then matched a turn up to 5 pixels short (#237)."""
    picture = Image.frombytes("RGB", (width, height), frame)
    small = picture.convert("L").resize(THUMB, Image.BILINEAR)
    flat = ImageChops.subtract(small, small.filter(ImageFilter.BoxBlur(3)), 1.0, 128)
    return ImageOps.autocontrast(flat, cutoff=1)


def _cost(a: Image.Image, b: Image.Image, dx: int, dy: int) -> float | None:
    """Mean difference where b, shifted back by (dx, dy), overlaps a."""
    w, h = a.size
    ow, oh = w - abs(dx), h - abs(dy)
    if ow * oh < MIN_OVERLAP * w * h:
        return None
    ax, ay = max(0, -dx), max(0, -dy)
    bx, by = max(0, dx), max(0, dy)
    part_a = a.crop((ax, ay, ax + ow, ay + oh))
    part_b = b.crop((bx, by, bx + ow, by + oh))
    # The mean from the histogram: the same integer sum and count as
    # ImageStat's mean, without its per-call object (#176).
    levels = ImageChops.difference(part_a, part_b).histogram()
    return sum(map(mul, _LEVELS, levels)) / (ow * oh)


def _best(
    a: Image.Image, b: Image.Image, xs: range, ys: range
) -> tuple[int, int, float] | None:
    best = None
    for dy in ys:
        for dx in xs:
            cost = _cost(a, b, dx, dy)
            if cost is not None and (best is None or cost < best[2]):
                best = (dx, dy, cost)
    return best


def measure_shift(
    a: Image.Image, b: Image.Image
) -> tuple[int, int, float, float] | None:
    """The shift (dx, dy) that b shows against a, in thumbnail pixels.

    b looks like a moved dx to the right and dy down. Also returns the
    match cost and the cost of no shift: a match is only worth trusting
    when it is clearly better than leaving the picture where it was.
    """
    if a.size != THUMB or b.size != THUMB:
        return None
    half_a = a.resize((THUMB[0] // 2, THUMB[1] // 2), Image.BILINEAR)
    half_b = b.resize((THUMB[0] // 2, THUMB[1] // 2), Image.BILINEAR)
    coarse = _best(
        half_a,
        half_b,
        # The same reach both ways: -21 // 2 was -11, not -10 (#175).
        range(-(MAX_DX // 2), MAX_DX // 2 + 1),
        range(-(MAX_DY // 2), MAX_DY // 2 + 1),
    )
    if coarse is None:
        return None
    cx, cy = coarse[0] * 2, coarse[1] * 2
    fine = _best(a, b, range(cx - 2, cx + 3), range(cy - 2, cy + 3))
    still = _cost(a, b, 0, 0)
    if fine is None or still is None:
        return None
    return fine[0], fine[1], fine[2], still


def subpixel(
    a: Image.Image, b: Image.Image, dx: int, dy: int
) -> tuple[float, float] | None:
    """The shift found at (dx, dy), to a fraction of a pixel (#199).

    A parabola through the match cost at the shift and one pixel either
    side, on each axis: a thumbnail pixel is most of a motor step, so the
    whole-pixel shift alone cannot say whether a step is left to go.
    """
    centre = _cost(a, b, dx, dy)
    if centre is None:
        return None
    found = []
    for axis in (0, 1):
        before = _cost(a, b, dx - (axis == 0), dy - (axis == 1))
        after = _cost(a, b, dx + (axis == 0), dy + (axis == 1))
        if before is None or after is None:
            return None
        bend = before - 2 * centre + after
        # Not a minimum (a flat or noisy view): no fraction to add.
        part = 0.0 if bend <= 0 else max(-0.5, min(0.5, (before - after) / (2 * bend)))
        found.append((dx, dy)[axis] + part)
    return found[0], found[1]
