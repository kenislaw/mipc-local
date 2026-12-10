"""The room around the camera's picture, kept from its still frames (#288).

A picture moved ahead of the camera's own (#211) leaves the window's
background where the new view comes in: the camera's picture of it is still
on its way. Where the camera looked before, the room is kept from the frames
shown at rest, and that strip is drawn from it. Where it has not looked, the
picture's own edge is stretched over the strip.

Places are thumbnail pixels: where a frame's top-left corner lies in the
room. A move's place is foretold from the steps sent and then found among
the frames kept around there, so the room is put together from the
pictures, not from the count of steps.
"""

from __future__ import annotations

import math
from operator import mul

from PIL import Image, ImageChops

from mipc_local.vision import THUMB

# Room pixels per thumbnail pixel for what is drawn: a quarter of a 1280-wide
# frame. The strip is shown while the picture moves, and only for a moment.
SCALE = 4
# Room pixels per side of one kept square.
CELL = 128
# How far a foretold place is searched, in thumbnail pixels: a press turns
# 0.8 to 1.3 times its steps, about 15 pixels off on a 50-step move.
FIND_MOST = 16
# A frame is only placed by the room when this share of it overlaps what is
# kept; less, and it is placed where foretold.
FIND_SHARE = 0.4
# The place found must match this much better than the middle of all those
# tried: on a plain or dark view every place matches about as well.
FIND_CLEAR = 0.7
# A picture whose colours differ by less than this, anywhere, has none.
GREY_MOST = 12

Place = tuple[float, float]
_LEVELS = range(256)


def _mean(diff: Image.Image, mask: Image.Image) -> tuple[float, int]:
    """The mean of ``diff`` where ``mask`` is set, and how many pixels."""
    count = mask.histogram()[255]
    if count == 0:
        return math.inf, 0
    kept = ImageChops.multiply(diff, mask)
    total = sum(map(mul, _LEVELS, kept.histogram()))
    return total / count, count


class Room:
    """What the camera showed at rest, where it showed it."""

    def __init__(self) -> None:
        # (column, row) -> (picture, mask) at SCALE, and the thumbnail
        # pictures (lead_thumb) the places are found by, per thumbnail cell.
        self._show: dict[tuple[int, int], tuple[Image.Image, Image.Image]] = {}
        self._look: dict[tuple[int, int], tuple[Image.Image, Image.Image]] = {}

    def clear(self) -> None:
        self._show.clear()
        self._look.clear()

    def empty(self) -> bool:
        return not self._show

    @staticmethod
    def _paste(
        cells: dict[tuple[int, int], tuple[Image.Image, Image.Image]],
        side: int,
        picture: Image.Image,
        x: int,
        y: int,
    ) -> None:
        w, h = picture.size
        for cy in range(math.floor(y / side), math.floor((y + h - 1) / side) + 1):
            for cx in range(math.floor(x / side), math.floor((x + w - 1) / side) + 1):
                cell = cells.get((cx, cy))
                if cell is None:
                    cell = (Image.new(picture.mode, (side, side)), Image.new("L", (side, side)))
                    cells[(cx, cy)] = cell
                at = (x - cx * side, y - cy * side)
                cell[0].paste(picture, at)
                cell[1].paste(255, (at[0], at[1], at[0] + w, at[1] + h))

    @staticmethod
    def _crop(
        cells: dict[tuple[int, int], tuple[Image.Image, Image.Image]],
        side: int,
        mode: str,
        box: tuple[int, int, int, int],
    ) -> tuple[Image.Image, Image.Image]:
        x0, y0, x1, y1 = box
        out = Image.new(mode, (x1 - x0, y1 - y0))
        mask = Image.new("L", (x1 - x0, y1 - y0))
        for cy in range(math.floor(y0 / side), math.floor((y1 - 1) / side) + 1):
            for cx in range(math.floor(x0 / side), math.floor((x1 - 1) / side) + 1):
                cell = cells.get((cx, cy))
                if cell is None:
                    continue
                at = (cx * side - x0, cy * side - y0)
                out.paste(cell[0], at)
                mask.paste(cell[1], at)
        return out, mask

    def put(self, picture: Image.Image, look: Image.Image, at: Place) -> None:
        """Keep a still frame (``picture`` RGB, ``look`` its lead
        thumbnail) whose top-left corner is at ``at``."""
        x, y = round(at[0]), round(at[1])
        small = picture.resize((THUMB[0] * SCALE, THUMB[1] * SCALE), Image.BILINEAR)
        self._paste(self._show, CELL, small, round(at[0] * SCALE), round(at[1] * SCALE))
        self._paste(self._look, CELL // SCALE, look, x, y)

    def find(self, look: Image.Image, near: Place) -> Place | None:
        """Where a frame's lead thumbnail lies in the room, searched within
        FIND_MOST of ``near``; None when the room shows too little of it or
        no place matches clearly."""
        w, h = look.size
        bx, by = round(near[0]) - FIND_MOST, round(near[1]) - FIND_MOST
        region, mask = self._crop(
            self._look, CELL // SCALE, "L", (bx, by, bx + w + 2 * FIND_MOST, by + h + 2 * FIND_MOST)
        )
        least = FIND_SHARE * w * h
        costs: dict[tuple[int, int], float] = {}

        def cost(dx: int, dy: int) -> float:
            key = (dx, dy)
            if key not in costs:
                box = (dx, dy, dx + w, dy + h)
                part = mask.crop(box)
                value, count = _mean(ImageChops.difference(region.crop(box), look), part)
                costs[key] = value if count >= least else math.inf
            return costs[key]

        span = range(0, 2 * FIND_MOST + 1, 2)
        coarse = [(cost(dx, dy), dx, dy) for dy in span for dx in span]
        finite = sorted(c for c, _, _ in coarse if c < math.inf)
        if not finite:
            return None
        _, cx, cy = min(coarse)
        best = min(
            (cost(dx, dy), dx, dy)
            for dy in range(max(0, cy - 1), min(2 * FIND_MOST, cy + 1) + 1)
            for dx in range(max(0, cx - 1), min(2 * FIND_MOST, cx + 1) + 1)
        )
        middle = finite[len(finite) // 2]
        # Strictly: a plain view matches everywhere equally well, at nothing.
        if best[0] >= FIND_CLEAR * middle:
            return None
        return float(bx + best[1]), float(by + best[2])

    def covers(self, at: Place, share: float = FIND_SHARE) -> bool:
        """Whether at least ``share`` of a frame at ``at`` is kept."""
        x, y = round(at[0]), round(at[1])
        _, mask = self._crop(self._look, CELL // SCALE, "L", (x, y, x + THUMB[0], y + THUMB[1]))
        return mask.histogram()[255] >= share * THUMB[0] * THUMB[1]

    def strip(
        self,
        picture: Image.Image,
        at: Place | None,
        per: tuple[float, float],
        side: str,
        depth: int,
        reach: int,
    ) -> Image.Image:
        """The strip beside the picture as shown, on ``side`` (left, right,
        top or bottom), ``depth`` pixels deep: the room where kept, else the
        picture's edge stretched; only that with ``at`` None. Left and right strips reach ``reach``
        pixels above and below the picture, for the corners. ``at`` is
        where the shown picture's top-left corner lies in the room, ``per``
        thumbnail pixels per shown pixel (fewer when zoomed in)."""
        w, h = picture.size
        if side in ("left", "right"):
            x0 = -depth if side == "left" else w
            box = (x0, -reach, x0 + depth, h + reach)
        else:
            y0 = -depth if side == "top" else h
            box = (0, y0, w, y0 + depth)
        out = edge(picture, side, depth, reach)
        if self._show and at is not None:
            kx, ky = per[0] * SCALE, per[1] * SCALE
            room = (
                round(at[0] * SCALE + box[0] * kx),
                round(at[1] * SCALE + box[1] * ky),
                round(at[0] * SCALE + box[2] * kx),
                round(at[1] * SCALE + box[3] * ky),
            )
            if room[2] > room[0] and room[3] > room[1]:
                kept, mask = self._crop(self._show, CELL, "RGB", room)
                if mask.getbbox() is not None:
                    size = out.size
                    out.paste(kept.resize(size, Image.BILINEAR), (0, 0), mask.resize(size, Image.NEAREST))
        return out


def grey(picture: Image.Image) -> bool:
    """Whether a picture has no colour: the camera's night picture. The
    room is kept for one kind at a time (#290 review)."""
    small = picture.convert("RGB").resize((16, 9))
    r, g, b = small.split()
    return max(ImageChops.difference(r, g).getextrema()[1], ImageChops.difference(g, b).getextrema()[1]) < GREY_MOST


def edge(picture: Image.Image, side: str, depth: int, reach: int) -> Image.Image:
    """The picture's edge on ``side`` stretched ``depth`` pixels out; left
    and right ones ``reach`` pixels past the top and bottom too, each the
    corner pixel."""
    w, h = picture.size
    if side in ("left", "right"):
        x = 0 if side == "left" else w - 1
        column = picture.crop((x, 0, x + 1, h))
        tall = Image.new(picture.mode, (1, h + 2 * reach))
        tall.paste(column, (0, reach))
        if reach:
            tall.paste(column.crop((0, 0, 1, 1)).resize((1, reach)), (0, 0))
            tall.paste(column.crop((0, h - 1, 1, h)).resize((1, reach)), (0, reach + h))
        return tall.resize((depth, h + 2 * reach))
    y = 0 if side == "top" else h - 1
    return picture.crop((0, y, w, y + 1)).resize((w, depth))
