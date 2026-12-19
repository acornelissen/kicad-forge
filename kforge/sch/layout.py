"""Placement: blocks of drawn things, packed onto a grid.

Everything the renderer draws is built at its own origin first, so its
extent is known before it is placed. A `Block` is a set of such drawings
with offsets; blocks nest (a part's units, a group of parts, a sheet).
Offsets are always whole grid steps, so a symbol origin that was on the
grid stays on it however deeply its block is nested.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from kforge.sch.geometry import GRID, Box
from kforge.sch.overlap import BORDER, PAPER, TITLE_BLOCK_H, TITLE_BLOCK_W

GAP = 2 * GRID  # clear space between neighbouring blocks
MARGIN = 2 * GRID  # clear space inside the frame


def grid_up(v: float) -> float:
    """The next grid line at or above v."""
    return round(math.ceil(round(v / GRID, 6)) * GRID, 4)


@dataclass
class Drawing:
    """One thing drawn at its own origin: a symbol unit or a sheet symbol.

    box is its full extent, text included, relative to that origin. emit
    returns its schematic items once it is placed at (x, y).
    """

    key: str
    box: Box
    emit: Callable[[float, float], list]


@dataclass
class Block:
    items: list[tuple[Drawing | Block, float, float]] = field(default_factory=list)

    @property
    def box(self) -> Box:
        out = None
        for item, dx, dy in self.items:
            b = item.box.moved(dx, dy)
            out = b if out is None else out.union(b)
        return out or Box(0, 0, 0, 0)

    def add(self, item: Drawing | Block, dx: float, dy: float) -> None:
        self.items.append((item, dx, dy))

    def emit(self, x: float, y: float) -> list:
        out = []
        for item, dx, dy in self.items:
            out += item.emit(x + dx, y + dy)
        return out


def at_corner(item: Drawing | Block, x: float, y: float) -> tuple[float, float]:
    """The grid offset that puts item's top-left corner at or just past x, y."""
    b = item.box
    return grid_up(x - b.x0), grid_up(y - b.y0)


def column(items: Sequence[Drawing | Block], max_height: float) -> Block:
    """Stack items top to bottom, starting a new column to the right when
    the next one would pass max_height."""
    out = Block()
    x = y = 0.0
    col_right = 0.0
    for it in items:
        b = it.box
        if y > 0 and y + b.height > max_height:
            x, y = col_right + GAP, 0.0
        dx, dy = at_corner(it, x, y)
        out.add(it, dx, dy)
        placed = b.moved(dx, dy)
        y = placed.y1 + GAP
        col_right = max(col_right, placed.x1)
    return out


def row(items: list[Drawing | Block]) -> Block:
    """Items side by side, tops aligned."""
    out = Block()
    x = 0.0
    for it in items:
        dx, dy = at_corner(it, x, 0.0)
        out.add(it, dx, dy)
        x = it.box.moved(dx, dy).x1 + GAP
    return out


def fit_page(blocks: list[Block]) -> tuple[str, list[tuple[float, float]]]:
    """Smallest paper, A4 upwards, that takes every block without touching
    the border, the title block or another block. Returns the paper and
    each block's offset."""
    for paper in ("A4", "A3", "A2", "A1", "A0"):
        placed = _fill(paper, blocks)
        if placed is not None:
            return paper, placed
    raise ValueError("content does not fit on A0")


PAGE_GAP = 2 * GAP  # between groups: wider than inside one, so groups read apart


def _fill(paper: str, blocks: list[Block]) -> list[tuple[float, float]] | None:
    """Leftmost, then topmost, free spot for each block in turn.

    Candidate corners are the frame's top-left and the right and bottom
    edges of everything already placed. Taking blocks in their given order
    keeps related groups near each other; taking the leftmost spot fills
    the space beside a narrow block instead of leaving it empty.
    """
    w, h = PAPER[paper]
    frame = Box(
        BORDER + MARGIN, BORDER + MARGIN, w - BORDER - MARGIN, h - BORDER - MARGIN
    )
    title = Box(
        w - BORDER - TITLE_BLOCK_W - MARGIN, h - BORDER - TITLE_BLOCK_H - MARGIN, w, h
    )
    taken: list[Box] = [title]
    out = []
    for blk in blocks:
        corners = {(frame.x0, frame.y0)}
        for b in taken[1:]:
            corners.add((b.x1 + PAGE_GAP, b.y0))
            corners.add((b.x0, b.y1 + PAGE_GAP))
        for x, y in sorted(corners):
            dx, dy = at_corner(blk, x, y)
            b = blk.box.moved(dx, dy)
            if b.x1 > frame.x1 or b.y1 > frame.y1:
                continue
            if any(b.overlaps(t.grown(PAGE_GAP - 1e-3)) for t in taken):
                continue
            taken.append(b)
            out.append((dx, dy))
            break
        else:
            return None
    return out
