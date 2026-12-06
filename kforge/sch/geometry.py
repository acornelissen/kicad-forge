"""Schematic geometry shared by the renderer and the overlap check.

Two frames meet here. Library symbols are drawn Y UP; the sheet is Y DOWN,
in millimetres, exactly as the numbers appear in a .kicad_sch file.
`to_sheet` is the one place that crosses between them.
"""

from __future__ import annotations

from dataclasses import dataclass

GRID = 1.27  # KiCad's default schematic grid; every connection point sits on it


@dataclass(frozen=True)
class Box:
    """An axis-aligned rectangle, x0 <= x1 and y0 <= y1."""

    x0: float
    y0: float
    x1: float
    y1: float

    @staticmethod
    def around(points: list[tuple[float, float]]) -> Box:
        xs = [p[0] for p in points]
        ys = [p[1] for p in points]
        return Box(min(xs), min(ys), max(xs), max(ys))

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def overlaps(self, other: Box) -> bool:
        """True when the interiors intersect. Touching edges do not count:
        two labels on adjacent 2.54 mm pins are meant to sit edge to edge."""
        eps = 1e-6
        return (
            self.x0 < other.x1 - eps
            and other.x0 < self.x1 - eps
            and self.y0 < other.y1 - eps
            and other.y0 < self.y1 - eps
        )

    def union(self, other: Box) -> Box:
        return Box(
            min(self.x0, other.x0),
            min(self.y0, other.y0),
            max(self.x1, other.x1),
            max(self.y1, other.y1),
        )

    def moved(self, dx: float, dy: float) -> Box:
        return Box(self.x0 + dx, self.y0 + dy, self.x1 + dx, self.y1 + dy)

    def grown(self, margin: float) -> Box:
        return Box(
            self.x0 - margin, self.y0 - margin, self.x1 + margin, self.y1 + margin
        )


def to_sheet(
    lx: float,
    ly: float,
    at_x: float,
    at_y: float,
    angle: int,
    mirror: str | None = None,
) -> tuple[float, float]:
    """A library point (Y up) on an instance placed at (at_x, at_y) with the
    given rotation and mirror, as sheet coordinates (Y down).

    KiCad rotates counter-clockwise as seen on screen. Mirror is applied in
    the library frame before rotation: `x` flips about the X axis (top to
    bottom), `y` about the Y axis (left to right).
    """
    x, y = lx, -ly
    if mirror == "x":
        y = -y
    elif mirror == "y":
        x = -x
    elif mirror is not None:
        raise ValueError(f"unknown mirror {mirror!r}")
    a = angle % 360
    if a == 0:
        rx, ry = x, y
    elif a == 90:
        rx, ry = y, -x
    elif a == 180:
        rx, ry = -x, -y
    elif a == 270:
        rx, ry = -y, x
    else:
        raise ValueError(f"symbol rotation {angle} is not a multiple of 90")
    return round(at_x + rx, 4), round(at_y + ry, 4)


# Direction a pin's wire leaves its connection point, on the sheet, for each
# library pin angle. A library pin's angle is the way it points from the
# connection point in towards the body, so the wire leaves the other way.
_OUTWARD = {0: (-1, 0), 90: (0, 1), 180: (1, 0), 270: (0, -1)}


def pin_outward(pin_angle: int, angle: int, mirror: str | None = None) -> tuple:
    """Unit vector, in sheet coordinates, pointing away from the body."""
    dx, dy = _OUTWARD[pin_angle % 360]
    # dx, dy are already Y down; push them through the same transform as a
    # point at the origin, which is rotation and mirror only.
    lx, ly = dx, -dy
    x, y = to_sheet(lx, ly, 0, 0, angle, mirror)
    return (round(x), round(y))


def snap(v: float) -> float:
    """Round to the schematic grid, so wires meet pins exactly."""
    return round(round(v / GRID) * GRID, 4)
