"""Where kforge board labels puts each reference label, worked out from
the board file.

It used to be found inside pcbnew (the SWIG mode "labels"). It is found
here the way pcbnew found it, so it needs no KiCad and reads a KiCad 11
board as it reads a KiCad 10 one; the backend only sets each label where
this says (kforge.board.edits.SetLabel).

What pcbnew measured, measured the same way:

  * A label's box as PCB_TEXT::GetBoundingBox gives it for KiCad's stroke
    font (kforge.board.stroke_font), turned with the label.
  * A part's box as FOOTPRINT::GetBoundingBox(false): its anchor grown by
    0.25 mm, its drawings, pads and zones, no text.
  * Each pad's copper as PAD::GetEffectiveShape, each silkscreen drawing
    and text as GetEffectiveShape, and a label clear of one by a gap when
    SHAPE::Collide says so, with Collide's own integer arithmetic.
  * The board outline as BOARD::GetBoardPolygonOutlines (from
    kforge.board.layout), a label's edge points tested against it as
    SHAPE_POLY_SET::Contains and SHAPE_LINE_CHAIN::SquaredDistance do.

What kforge cannot measure as KiCad does is refused, naming the part or
the drawing and what to change: a reference or silkscreen text in a font
other than KiCad's own, knocked out, or with characters outside printable
ASCII; silkscreen text boxes, dimensions, tables, barcodes and images;
Bezier curves on the silkscreen; chamfered pads; and a board of several
outlines.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.board import layout as lay
from kforge.board import stroke_font as font
from kforge.model.from_pcb import _check_version, load_project_rules, placement
from kforge.sexpr import Node, parse_file

Point = tuple[int, int]
Box = tuple[int, int, int, int]  # left, top, right, bottom, as BOX2I has them

STEP = 500_000  # how far apart the spots tried round a part are
MIN_SIZE, MAX_SIZE = 1_000, 250_000_000  # nm: TEXT_MIN_SIZE_MM, TEXT_MAX_SIZE_MM


@dataclass
class Placed:
    """One reference label as kforge board labels leaves it."""

    uuid: str
    ref: str
    layer: str
    at: Point
    angle: float


@dataclass
class Plan:
    labels: list[Placed]
    placed: int
    fab: list[str]


# KiCad 11's first board file version to keep a footprint's points and
# zones relative to the footprint (FIRST_FP_AFFINE_TRANSFORM); KiCad 10
# kept them on the board.
FIRST_FP_AFFINE_TRANSFORM = 20260616

# --- integer geometry, as KiCad's SEG, SHAPE_RECT and SHAPE_LINE_CHAIN ---------


def _cdiv(a: int, b: int) -> int:
    """C++ integer division: toward zero."""
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b > 0) else -q


def _rescale(num: int, value: int, den: int) -> int:
    """KiCad's rescale(): num * value / den rounded to nearest, halves
    away from zero."""
    n = num * value
    if (n < 0) != (den < 0):
        return _cdiv(n - _cdiv(den, 2), den)
    return _cdiv(n + _cdiv(den, 2), den)


def _nearest(a: Point, b: Point, p: Point) -> Point:
    """SEG::NearestPoint."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 == 0:
        return a
    t = dx * (p[0] - a[0]) + dy * (p[1] - a[1])
    if t < 0:
        return a
    if t > l2:
        return b
    return a[0] + _rescale(t, dx, l2), a[1] + _rescale(t, dy, l2)


def _point_sq(a: Point, b: Point, p: Point) -> int:
    """SEG::SquaredDistance to a point, its double arithmetic included."""
    abx, aby = b[0] - a[0], b[1] - a[1]
    apx, apy = p[0] - a[0], p[1] - a[1]
    e = apx * abx + apy * aby
    if e <= 0:
        return apx * apx + apy * apy
    f = abx * abx + aby * aby
    if e >= f:
        bpx, bpy = p[0] - b[0], p[1] - b[1]
        return bpx * bpx + bpy * bpy
    g = float(apx * apx + apy * apy) - (float(e) * float(e)) / float(f)
    if g < 0:
        return 0
    return font.kiround(g)


def _cross(ax: int, ay: int, bx: int, by: int) -> int:
    return ax * by - ay * bx


def _intersects(a: Point, b: Point, c: Point, d: Point) -> bool:
    """SEG::Intersects: do segments ab and cd share a point?"""
    if (
        max(a[0], b[0]) < min(c[0], d[0])
        or max(c[0], d[0]) < min(a[0], b[0])
        or max(a[1], b[1]) < min(c[1], d[1])
        or max(c[1], d[1]) < min(a[1], b[1])
    ):
        return False
    d1x, d1y = b[0] - a[0], b[1] - a[1]
    d2x, d2y = d[0] - c[0], d[1] - c[1]
    ox, oy = c[0] - a[0], c[1] - a[1]
    det = _cross(d2x, d2y, d1x, d1y)
    if det == 0:
        if _cross(d1x, d1y, ox, oy) != 0:
            return False
        axis = 0 if abs(d1x) >= abs(d1y) else 1
        lo1, hi1 = sorted((a[axis], b[axis]))
        lo2, hi2 = sorted((c[axis], d[axis]))
        return hi1 >= lo2 and hi2 >= lo1
    p2 = _cross(d2x, d2y, ox, oy)
    p1 = _cross(d1x, d1y, ox, oy)
    if det > 0:
        return 0 <= p1 <= det and 0 <= p2 <= det
    return det <= p1 <= 0 and det <= p2 <= 0


def _seg_seg_sq(a: Point, b: Point, c: Point, d: Point) -> int:
    """SEG::SquaredDistance between segments ab and cd."""
    if a == b:
        return _point_sq(c, d, a)
    if c == d:
        return _point_sq(a, b, c)
    if _intersects(a, b, c, d):
        return 0
    best = None
    for p, q in (
        (_nearest(c, d, a), a),
        (_nearest(c, d, b), b),
        (_nearest(a, b, c), c),
        (_nearest(a, b, d), d),
    ):
        s = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2
        best = s if best is None else min(best, s)
    return best or 0


def _isqrt_round(v: int) -> int:
    return font.kiround(math.sqrt(v))


def _seg_collide(a: Point, b: Point, c: Point, d: Point, clearance: int) -> bool:
    """SEG::Collide."""
    if a == b:
        dist = _isqrt_round(_point_sq(c, d, a))
        return dist == 0 or dist < clearance
    if c == d:
        dist = _isqrt_round(_point_sq(a, b, c))
        return dist == 0 or dist < clearance
    if _intersects(a, b, c, d):
        return True
    sq = [
        _point_sq(a, b, c),
        _point_sq(a, b, d),
        _point_sq(c, d, a),
        _point_sq(c, d, b),
    ]
    if 0 in sq:
        return True
    return min(sq) < clearance * clearance


def _corners(r: Box) -> list[Point]:
    """SHAPE_RECT::Outline's points."""
    return [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]


def _sides(r: Box) -> list[tuple[Point, Point]]:
    """The sides SHAPE_RECT::Collide measures to, in its order."""
    c = [(r[0], r[1]), (r[0], r[3]), (r[2], r[3]), (r[2], r[1]), (r[0], r[1])]
    return list(itertools.pairwise(c))


def _contains(r: Box, p: Point) -> bool:
    return r[0] <= p[0] <= r[2] and r[1] <= p[1] <= r[3]


def _point_inside(pts: list[Point], p: Point) -> bool:
    """SHAPE_LINE_CHAIN_BASE::PointInside, at no accuracy."""
    n = len(pts)
    if n < 3:
        return False
    inside = False
    for i in range(n):
        p1, p2 = pts[i], pts[(i + 1) % n]
        if _crosses(p1, p2, p):
            inside = not inside
    return inside


def _crosses(p1: Point, p2: Point, p: Point) -> bool:
    """Does the edge p1 p2 cross the ray from p in +x (PointInside)?"""
    if (p1[1] >= p[1]) == (p2[1] >= p[1]):
        return False
    d = _rescale(p2[0] - p1[0], p[1] - p1[1], p2[1] - p1[1])
    return p[0] - p1[0] < d


def _rect_seg(r: Box, a: Point, b: Point, clearance: int) -> bool:
    """SHAPE_RECT::Collide with a segment's centre line."""
    if _contains(r, a) or _contains(r, b):
        return True
    best = min(_seg_seg_sq(s, t, a, b) for s, t in _sides(r))
    return best == 0 or best < clearance * clearance


# --- shapes ----------------------------------------------------------------------
#
# A shape is a tuple as KiCad's SHAPE classes hold it, in nanometres:
# ("rect", box), ("circle", centre, radius), ("seg", a, b, width),
# ("simple", points) and ("arc", centre, start, mid, end, width), an arc
# going from start through mid to end; a full circle has start == end.


def _shape_box(shape) -> Box:
    """Its bounding box, grown by its width: for the cheap test first."""
    kind = shape[0]
    if kind == "rect":
        return shape[1]
    if kind == "circle":
        (x, y), r = shape[1], shape[2]
        return x - r, y - r, x + r, y + r
    if kind == "seg":
        (ax, ay), (bx, by), w = shape[1], shape[2], shape[3]
        h = w // 2 + 1
        return min(ax, bx) - h, min(ay, by) - h, max(ax, bx) + h, max(ay, by) + h
    if kind == "simple":
        return lay._bbox(shape[1])
    (cx, cy), s, w = shape[1], shape[2], shape[5]
    r = math.dist((cx, cy), s) + w / 2 + 2
    return (
        math.floor(cx - r),
        math.floor(cy - r),
        math.ceil(cx + r),
        math.ceil(cy + r),
    )


def collides(shape, r: Box, clearance: int) -> bool:
    """SHAPE::Collide of one shape with the label's rectangle (SHAPE_RECT)
    at a clearance, as collideSingleShapes dispatches it."""
    kind = shape[0]
    if kind == "rect":
        if clearance == 0:
            p = shape[1]
            return p[0] <= r[2] and r[0] <= p[2] and p[1] <= r[3] and r[1] <= p[3]
        return _chains_collide(_corners(shape[1]), _corners(r), clearance)
    if kind == "circle":
        c, rad = shape[1], shape[2]
        if _contains(r, c):
            return True
        best = None
        for s, t in _sides(r):
            q = _nearest(s, t, c)
            d = (q[0] - c[0]) ** 2 + (q[1] - c[1]) ** 2
            best = d if best is None else min(best, d)
        reach = clearance + rad
        return best == 0 or best < reach * reach
    if kind == "seg":
        return _rect_seg(r, shape[1], shape[2], clearance + shape[3] // 2)
    if kind == "simple":
        pts = shape[1]
        centre = (r[0] + (r[2] - r[0]) // 2, r[1] + (r[3] - r[1]) // 2)
        if _point_inside(pts, centre):
            return True
        n = len(pts)
        return any(_rect_seg(r, pts[i], pts[(i + 1) % n], clearance) for i in range(n))
    return _arc_collides(shape, r, clearance)


def _chains_collide(a: list[Point], b: list[Point], clearance: int) -> bool:
    """Collide of two closed line chains (SHAPE_LINE_CHAIN_BASE)."""
    if _point_inside(b, a[0]) or _point_inside(a, b[0]):
        return True
    sa = list(zip(a, a[1:] + a[:1], strict=False))
    sb = list(zip(b, b[1:] + b[:1], strict=False))
    return any(_seg_collide(p, q, s, t, clearance) for p, q in sa for s, t in sb)


# Arcs are measured as KiCad measures them (SHAPE_ARC built from the
# drawing's centre, start and angle, then NearestPoints to the label's
# sides), its rounding included: a label often sits exactly the clearance
# from an arc on a round-numbered footprint, and a float answer tips over.


def _arc_collides(shape, r: Box, clearance: int) -> bool:
    """Collide of an arc (SHAPE_ARC) with the rectangle. KiCad measures to
    the rectangle's sides only, so an arc wholly inside the label and clear
    of its sides does not collide."""
    _, c0, s0, _, _, w = shape
    angle = _arc_angle(c0, s0, shape[4])
    s = s0
    m = _round_pt(_ki_rotate(s0, c0, -angle / 2.0))
    e = _round_pt(_ki_rotate(s0, c0, -angle))
    if s != e and _approx_collinear(s, m, e):
        return _rect_seg(r, s, e, clearance + w // 2)
    c = lay._arc_centre(s, m, e)
    if c is None:
        return _rect_seg(r, s, e, clearance + w // 2)
    arc = _Arc(c, s, m, e, w)
    sides = _outline_sides(r)
    best = arc.nearest_points(*sides[0])
    for a, b in sides[1:]:
        got = arc.nearest_points(a, b)
        if got[2] < best[2]:
            best = got
    arc_pt, seg_pt, _ = best
    dist_sq = _sq(arc_pt, seg_pt)
    return dist_sq == 0 or dist_sq < clearance * clearance


def _approx_collinear(s: Point, m: Point, e: Point) -> bool:
    """SHAPE_ARC::IsEffectiveLine: start, mid and end within a nanometre
    of one line, the arc running one way along it."""
    (ax, ay), (bx, by) = s, m
    qa, qb = ay - by, bx - ax
    qc = -qa * ax - qb * ay
    norm = qa * qa + qb * qb
    if norm == 0:
        return False
    for px, py in (m, e):
        dist = qa * px + qb * py + qc
        if dist * dist > norm:
            return False
    return (m[0] - s[0]) * (e[0] - m[0]) + (m[1] - s[1]) * (e[1] - m[1]) > 0


def _outline_sides(r: Box) -> list[tuple[Point, Point]]:
    """SHAPE_RECT::Outline's segments, in its order."""
    c = [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3]), (r[0], r[1])]
    return list(itertools.pairwise(c))


def _sq(a: Point, b: Point) -> int:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2


def _round_pt(p) -> Point:
    return font.kiround(p[0]), font.kiround(p[1])


def _norm360(deg: float) -> float:
    """EDA_ANGLE::Normalize."""
    while deg < 0.0:
        deg += 360.0
    while deg >= 360.0:
        deg -= 360.0
    return deg


def _angle_of(v) -> float:
    """EDA_ANGLE of a vector, as constructed: in (-180, 180]."""
    x, y = v
    if x == 0 and y == 0:
        return 0.0
    if y == 0:
        return 0.0 if x >= 0 else -180.0
    if x == 0:
        return 90.0 if y >= 0 else -90.0
    if x == y:
        return 45.0 if x >= 0 else -135.0
    if x == -y:
        return -45.0 if x >= 0 else 135.0
    return math.atan2(y, x) / (math.pi / 180.0)


_SQRT1_2 = 0.70710678118654752440


def _sin_cos(deg: float) -> tuple[float, float]:
    """EDA_ANGLE::Sin and Cos of a normalised angle, exact where KiCad's are."""
    sin = {0.0: 0.0, 180.0: 0.0, 45.0: _SQRT1_2, 135.0: _SQRT1_2,
           225.0: -_SQRT1_2, 315.0: -_SQRT1_2, 90.0: 1.0, 270.0: -1.0}  # fmt: skip
    cos = {0.0: 1.0, 180.0: -1.0, 90.0: 0.0, 270.0: 0.0, 45.0: _SQRT1_2,
           315.0: _SQRT1_2, 135.0: -_SQRT1_2, 225.0: -_SQRT1_2}  # fmt: skip
    rad = deg * (math.pi / 180.0)
    return sin.get(deg, math.sin(rad)), cos.get(deg, math.cos(rad))


def _ki_rotate(p: Point, c: Point, deg: float) -> tuple[float, float]:
    """RotatePoint of a point about a centre, in doubles."""
    a = _norm360(deg)
    x, y = float(p[0] - c[0]), float(p[1] - c[1])
    if a == 90.0:
        x, y = y, -x
    elif a == 180.0:
        x, y = -x, -y
    elif a == 270.0:
        x, y = -y, x
    elif a != 0.0:
        sin, cos = _sin_cos(a)
        x, y = y * sin + x * cos, y * cos - x * sin
    return x + c[0], y + c[1]


def _arc_angle(c: Point, s: Point, e: Point) -> float:
    """EDA_SHAPE::GetArcAngle: from start round to end, angle rising."""
    a0 = _angle_of((s[0] - c[0], s[1] - c[1]))
    a1 = _angle_of((e[0] - c[0], e[1] - c[1]))
    if a1 == a0:
        a1 = a0 + 360.0
    while a1 < a0:
        a1 += 360.0
    return a1 - a0


def _norm_int(v: Point) -> int:
    """VECTOR2::EuclideanNorm of an integer vector."""
    x, y = abs(v[0]), abs(v[1])
    if x == y:
        return font.kiround(x * math.sqrt(2.0))
    if x == 0:
        return y
    if y == 0:
        return x
    return font.kiround(math.hypot(x, y))


def _resize(v: Point, length: int) -> Point:
    """VECTOR2I::Resize."""
    x, y = v
    if x == 0 and y == 0:
        return 0, 0
    if abs(x) == abs(y):
        nx = ny = abs(length) * _SQRT1_2
    else:
        xs, ys = x * x, y * y
        ls, ns = xs + ys, length * length
        nx = math.sqrt(float(_rescale(ns, xs, ls)))
        ny = math.sqrt(float(_rescale(ns, ys, ls)))
    rx = -font.kiround(nx) if x < 0 else font.kiround(nx)
    ry = -font.kiround(ny) if y < 0 else font.kiround(ny)
    sign = (length > 0) - (length < 0)
    return rx * sign, ry * sign


class _Arc:
    """The SHAPE_ARC parts NearestPoints to a segment uses."""

    def __init__(self, c: Point, s: Point, m: Point, e: Point, w: int):
        self.c, self.s, self.e, self.w = c, s, e, w
        dx, dy = float(s[0] - c[0]), float(s[1] - c[1])
        self.radius = int(math.sqrt(dx * dx + dy * dy))  # CIRCLE takes an int
        v1 = (e[0] - m[0], e[1] - m[1])
        v2 = (s[0] - m[0], s[1] - m[1])
        ccw = v1[0] * v2[1] - v1[1] * v2[0] > 0
        self.start = _norm360(_angle_of((s[0] - c[0], s[1] - c[1])))
        if s == e:
            central = 360.0
        else:
            central = _angle_of((e[0] - c[0], e[1] - c[1])) - _angle_of(
                (s[0] - c[0], s[1] - c[1])
            )
            if ccw and central < 0.0:
                central += 360.0
            elif not ccw and central > 0.0:
                central -= 360.0
        self.central = central

    def holds(self, p: Point) -> bool:
        """sliceContainsPoint."""
        sa, ca = self.start, self.central
        ea = sa + ca
        phi = _norm360(_angle_of((p[0] - self.c[0], p[1] - self.c[1])))
        if ca >= 0.0:
            while phi < sa:
                phi += 360.0
            return sa <= phi <= ea
        while phi > sa:
            phi -= 360.0
        return ea <= phi <= sa

    def circle_nearest(self, p: Point) -> Point:
        """CIRCLE::NearestPoint."""
        v = (p[0] - self.c[0], p[1] - self.c[1])
        if v == (0, 0):
            v = (1, 0)
        rx, ry = _resize(v, self.radius)
        return rx + self.c[0], ry + self.c[1]

    def crossings(self, a: Point, b: Point) -> list[Point]:
        """CIRCLE::Intersect with a segment."""
        d = (b[0] - a[0], b[1] - a[1])
        l2 = d[0] * d[0] + d[1] * d[1]
        if l2 == 0:
            m = a
        else:
            t = d[0] * (self.c[0] - a[0]) + d[1] * (self.c[1] - a[1])
            m = (a[0] + _rescale(t, d[0], l2), a[1] + _rescale(t, d[1], l2))
        om = _norm_int((m[0] - self.c[0], m[1] - self.c[1]))
        r = self.radius
        if om > r + 4:
            found = []
        elif om >= r - 4:
            found = [m]
        else:
            vx, vy = _resize(d, int(math.sqrt(float(r * r - om * om))))
            found = [(vx + m[0], vy + m[1]), (-vx + m[0], -vy + m[1])]
        return [p for p in found if _point_sq(a, b, p) <= 3]

    def nearest_points(self, a: Point, b: Point) -> tuple[Point, Point, int]:
        """SHAPE_ARC::NearestPoints to a segment: the point on the arc's
        edge, the point on the segment, and the distance squared."""
        for p in self.crossings(a, b):
            if self.holds(p):
                return p, p, 0
        best = None
        pa = pb = a
        for p in (a, b):
            if self.holds(p):
                q = self.circle_nearest(p)
                d = _sq(p, q)
                if best is None or d < best:
                    best, pa, pb = d, q, p
        for p in (self.s, self.e):
            q = _nearest(a, b, p)
            d = _sq(p, q)
            if best is None or d < best:
                best, pa, pb = d, p, q
        q = _nearest(a, b, self.c)
        if self.holds(q):
            n = self.circle_nearest(q)
            d = _sq(q, n)
            if best is None or d < best:
                # KiCad puts the segment's point first here.
                best, pa, pb = d, q, n
        half = self.w // 2
        dx, dy = _resize((pb[0] - pa[0], pb[1] - pa[1]), half)
        pa = (pa[0] + dx, pa[1] + dy)
        assert best is not None
        return pa, pb, 0 if best < half * half else _sq(pa, pb)


class _Shapes:
    """Shapes found by the grid cells their boxes cover, so a label is
    measured only against what is near it."""

    CELL = 2_000_000

    def __init__(self, shapes: list):
        self.items = [(s, _shape_box(s)) for s in shapes]
        self.grid: dict[tuple[int, int], list[int]] = {}
        for i, (_, b) in enumerate(self.items):
            for key in self._cells(b):
                self.grid.setdefault(key, []).append(i)

    def _cells(self, b: Box):
        n = self.CELL
        for gx in range(b[0] // n, b[2] // n + 1):
            for gy in range(b[1] // n, b[3] // n + 1):
                yield gx, gy

    def near(self, r: Box, reach: int):
        grown = (r[0] - reach, r[1] - reach, r[2] + reach, r[3] + reach)
        seen = set()
        for key in self._cells(grown):
            for i in self.grid.get(key, ()):
                if i in seen:
                    continue
                seen.add(i)
                s, b = self.items[i]
                if (
                    b[0] <= grown[2]
                    and grown[0] <= b[2]
                    and b[1] <= grown[3]
                    and grown[1] <= b[3]
                ):
                    yield s

    def hit(self, r: Box, clearance: int) -> bool:
        return any(collides(s, r, clearance) for s in self.near(r, clearance + 2))


# --- the board outline --------------------------------------------------------------


class _Outline:
    """The board's outline and holes, as SHAPE_POLY_SET::Contains and the
    first outline's SquaredDistance see them."""

    CELL = 2_000_000

    def __init__(self, outlines: list[list[Point]], holes: list[list[Point]]):
        # Every edge of every ring, by the bands of y it spans: a point is
        # inside when a ray from it crosses an odd number of them.
        self.bands: dict[int, list[tuple[Point, Point]]] = {}
        for ring in outlines + holes:
            for a, b in zip(ring, ring[1:] + ring[:1], strict=False):
                if a[1] == b[1]:
                    continue
                lo, hi = sorted((a[1], b[1]))
                for band in range(lo // self.CELL, hi // self.CELL + 1):
                    self.bands.setdefault(band, []).append((a, b))
        self.rim = list(
            zip(outlines[0], outlines[0][1:] + outlines[0][:1], strict=False)
        )
        self.grid: dict[tuple[int, int], list[int]] = {}
        for i, (a, b) in enumerate(self.rim):
            for gx in range(
                min(a[0], b[0]) // self.CELL, max(a[0], b[0]) // self.CELL + 1
            ):
                for gy in range(
                    min(a[1], b[1]) // self.CELL, max(a[1], b[1]) // self.CELL + 1
                ):
                    self.grid.setdefault((gx, gy), []).append(i)

    def contains(self, p: Point) -> bool:
        """Inside an odd number of rings: in an outline and out of its
        holes, or on an island in a hole."""
        edges = self.bands.get(p[1] // self.CELL, ())
        return sum(_crosses(a, b, p) for a, b in edges) % 2 == 1

    def near_rim(self, p: Point, edge: int) -> bool:
        """Is p nearer the first outline than `edge`?"""
        n = self.CELL
        reach = edge + 2
        seen = set()
        for gx in range((p[0] - reach) // n, (p[0] + reach) // n + 1):
            for gy in range((p[1] - reach) // n, (p[1] + reach) // n + 1):
                for i in self.grid.get((gx, gy), ()):
                    if i in seen:
                        continue
                    seen.add(i)
                    a, b = self.rim[i]
                    if _point_sq(a, b, p) < edge * edge:
                        return True
        return False


# --- reading the board ---------------------------------------------------------------


def _flag(node: Node | None, name: str) -> bool:
    """A yes/no token: (name yes), or a bare `name` in older files."""
    if node is None:
        return False
    child = node.first(name)
    if child is not None:
        return not child.atoms() or child.atom() == "yes"
    return name in node.atoms()


def _angle(node: Node) -> float:
    at = node.first("at")
    a = at.atoms() if at is not None else []
    return float(a[2]) if len(a) > 2 else 0.0


@dataclass
class _Text:
    """A text as KiCad draws it, on the board."""

    text: str
    pos: Point
    size: Point  # x (width), y (height)
    thickness: int
    angle: float  # as drawn: GetDrawRotation
    mirrored: bool
    h: str
    v: str
    italic: bool
    bold: bool

    def pen(self) -> int:
        """EDA_TEXT::GetEffectiveTextPenWidth."""
        pen = self.thickness
        if pen <= 1:
            pen = font.kiround(self.size[0] / (5.0 if self.bold else 8.0))
        return min(pen, font.kiround(min(abs(self.size[0]), abs(self.size[1])) * 0.25))


def _effects(node: Node, owner: str, what: str) -> dict:
    """A text's font and justification, refusing what kforge cannot draw."""
    eff = node.first("effects")
    fnt = eff.first("font") if eff is not None else None
    face = fnt.first("face") if fnt is not None else None
    if face is not None and face.atoms() and face.atom() not in ("", "KiCad Font"):
        raise ForgeError(
            f"{owner}: {what} is set in the font {face.atom()}, which kforge "
            "cannot measure; set it in KiCad's own font (KiCad Font) in its "
            "text properties"
        )
    size = fnt.first("size") if fnt is not None else None
    s = size.atoms() if size is not None else []
    height = lay._nm(s[0]) if s else 1_000_000
    width = lay._nm(s[1]) if len(s) > 1 else height
    th = fnt.first("thickness") if fnt is not None else None
    just = eff.first("justify") if eff is not None else None
    words = just.atoms() if just is not None else []
    return {
        "size": (width, height),
        "thickness": lay._nm(th.atom()) if th is not None and th.atoms() else 0,
        "mirrored": "mirror" in words,
        "h": "left" if "left" in words else "right" if "right" in words else "center",
        "v": "top" if "top" in words else "bottom" if "bottom" in words else "center",
        "italic": _flag(fnt, "italic"),
        "bold": _flag(fnt, "bold"),
        "hidden": _flag(node, "hide") or _flag(eff, "hide"),
    }


def _knocked_out(node: Node) -> bool:
    layer = node.first("layer")
    return layer is not None and "knockout" in layer.atoms()[1:]


@dataclass
class _Part:
    uuid: str
    ref: str
    back: bool
    pos: Point
    rot: float
    out_of_bom: bool
    pads: list[lay._Pad]
    pad_nodes: list[Node]
    node: Node
    owner: str
    italic: bool = False
    shapes: list = field(default_factory=list)  # (layer, shape) on the silkscreen
    box: Box = (0, 0, 0, 0)


def _move(fp: _Part, p: Point) -> Point:
    return lay._add(fp.pos, lay._rotate(p, fp.rot))


def _arc_points(node: Node):
    return [lay._xy(node, h) for h in ("start", "mid", "end")]


def _drawn(node: Node, move, turn: float, owner: str):
    """A gr_* or fp_* drawing as KiCad holds it on the board, and its
    width and fill: ("seg", a, b), ("circle", centre, end),
    ("arc", centre, start, mid, end), ("rect", corners) or ("poly", pts)."""
    kind = node.head.split("_", 1)[1]
    width = lay._width(node)
    fill = node.first("fill")
    filled = fill is not None and bool(fill.atoms()) and fill.atom() in ("yes", "solid")
    if kind == "line":
        a, b = lay._xy(node, "start"), lay._xy(node, "end")
        if a is None or b is None:
            return None
        return ("seg", move(a), move(b)), width, filled
    if kind == "circle":
        c, e = lay._xy(node, "center"), lay._xy(node, "end")
        if c is None or e is None:
            return None
        return ("circle", move(c), move(e)), width, filled
    if kind == "arc":
        s, m, e = _arc_points(node)
        if s is None or m is None or e is None:
            return None
        # KiCad finds the centre where the arc is drawn, in its footprint's
        # own frame, then turns it with the footprint.
        c = lay._arc_centre(s, m, e)
        if c is None:
            return ("seg", move(s), move(e)), width, filled
        # KiCad keeps an arc running with its angle rising from its start,
        # and swaps the ends of one drawn the other way (SetArcGeometry).
        mid = _round_pt(_ki_rotate(s, c, -_arc_angle(c, s, e) / 2.0))
        if _sq(mid, m) > _sq(mid, c):
            s, e = e, s
        return ("arc", move(c), move(s), move(m), move(e)), width, filled
    if kind == "rect":
        radius = node.first("radius")
        if radius is not None and radius.atoms() and float(radius.atom()) != 0:
            raise ForgeError(
                f"{owner}: a rectangle with rounded corners on {lay._layer(node)}, "
                "which kforge cannot measure; draw it as lines and arcs"
            )
        a, b = lay._xy(node, "start"), lay._xy(node, "end")
        if a is None or b is None:
            return None
        return (
            ("poly", [move(p) for p in (a, (b[0], a[1]), b, (a[0], b[1]))]),
            width,
            filled,
        )
    if kind == "poly":
        pts = [move(p) for p in lay._pts(node, owner)]
        return (("poly", pts), width, filled) if pts else None
    raise ForgeError(
        f"{owner}: a {node.head} on {lay._layer(node)}, which kforge cannot "
        "measure; draw it as lines and arcs"
    )


def _effective(drawn) -> list:
    """EDA_SHAPE::MakeEffectiveShapes."""
    (kind, *pts), width, filled = drawn
    if kind == "seg":
        return [("seg", pts[0], pts[1], width)]
    if kind == "circle":
        c, e = pts
        radius = font.kiround(math.dist(c, e))
        out: list = [("circle", c, radius)] if filled else []
        if width > 0 or not filled:
            out.append(("arc", c, e, (2 * c[0] - e[0], 2 * c[1] - e[1]), e, width))
        return out
    if kind == "arc":
        c, s, m, e = pts
        return [("arc", c, s, m, e, width)]
    poly = pts[0]
    out: list = [("simple", poly)] if filled else []
    if width > 0 or not filled:
        n = len(poly)
        out += [("seg", poly[i], poly[(i + 1) % n], width) for i in range(n)]
    return out


def _drawn_box(drawn) -> Box:
    """EDA_SHAPE::getBoundingBox, grown by half the line width."""
    (kind, *pts), width, filled = drawn
    if kind == "seg":
        box = lay._bbox(pts)
    elif kind == "circle":
        c, e = pts
        r = font.kiround(math.dist(c, e))
        box = c[0] - r, c[1] - r, c[0] + r, c[1] + r
    elif kind == "arc":
        box = _arc_box(*pts, filled)
    else:
        box = lay._bbox(pts[0])
    return lay._grow(box, max(0, width) // 2)


def _deg(v) -> float:
    """EDA_ANGLE of a vector, in [0, 360)."""
    x, y = v
    if x == 0 and y == 0:
        a = 0.0
    elif y == 0:
        a = 0.0 if x >= 0 else -180.0
    elif x == 0:
        a = 90.0 if y >= 0 else -90.0
    elif x == y:
        a = 45.0 if x >= 0 else -135.0
    elif x == -y:
        a = -45.0 if x >= 0 else 135.0
    else:
        a = math.degrees(math.atan2(y, x))
    while a < 0:
        a += 360.0
    while a >= 360.0:
        a -= 360.0
    return a


def _arc_box(c: Point, s: Point, m: Point, e: Point, filled: bool) -> Box:
    """EDA_SHAPE::computeArcBBox, with the arc's ends in KiCad's order."""
    if _clockwise(c, s, m, e):
        s, e = e, s
    pts = [s, e] + ([c] if filled else [])
    r = font.kiround(math.dist(c, s))
    t1 = _deg((s[0] - c[0], s[1] - c[1]))
    t2 = _deg((e[0] - c[0], e[1] - c[1]))
    if t1 == t2:
        t2 += 360.0
    while t2 < t1:
        t2 += 360.0
    t2 %= 360.0
    extremes = ((0.0, (r, 0)), (90.0, (0, r)), (180.0, (-r, 0)), (270.0, (0, -r)))
    for at, (dx, dy) in extremes:
        if (t2 > t1 and t1 < at < t2) or (t2 <= t1 and (t1 < at or t2 > at)):
            pts.append((c[0] + dx, c[1] + dy))
    return lay._bbox(pts)


def _clockwise(c: Point, s: Point, m: Point, e: Point) -> bool:
    """Does the arc run from s through m to e with its angle falling? KiCad
    keeps an arc with its angle rising, and swaps its ends to."""
    a0, am, a1 = (_deg((p[0] - c[0], p[1] - c[1])) for p in (s, m, e))
    return (am - a0) % 360.0 > (a1 - a0) % 360.0


def _resolve(text: str, fp: _Part | None, owner: str) -> str:
    """The text as shown: ${REFERENCE} and ${VALUE} of its part resolved."""
    if "${" not in text:
        return text
    if fp is not None:
        props = fp.node.properties()
        text = text.replace("${REFERENCE}", fp.ref)
        text = text.replace("${VALUE}", props.get("Value", ""))
    if "${" in text:
        raise ForgeError(
            f"{owner}: the silkscreen text {text!r} names a variable kforge "
            "cannot resolve; write the text out in KiCad"
        )
    return text


def _text(node: Node, fp: _Part | None, owner: str) -> _Text | None:
    """A gr_text or fp_text as KiCad draws it, None when hidden."""
    eff = _effects(node, owner, f"the silkscreen text {node.atoms()[-1]!r}")
    if eff["hidden"]:
        return None
    if _knocked_out(node):
        raise ForgeError(
            f"{owner}: a knocked-out silkscreen text, which kforge cannot "
            "measure; turn knockout off in its properties"
        )
    raw = node.atom(1) if node.head == "fp_text" else node.atom(0)
    text = _resolve(raw, fp, owner)
    if not font.supported(text.replace("\n", "")):
        raise ForgeError(
            f"{owner}: the silkscreen text {text!r} has characters kforge "
            "cannot measure in KiCad's font (it knows printable ASCII only)"
        )
    at = node.first("at")
    a = at.atoms() if at is not None else []
    local = (lay._nm(a[0]), lay._nm(a[1])) if len(a) >= 2 else (0, 0)
    angle = _angle(node) % 360.0
    if fp is not None:
        pos = _move(fp, local)
        # KiCad keeps a footprint's text upright unless told not to.
        if not _flag(node, "unlocked"):
            while angle > 90.0:
                angle -= 180.0
            while angle <= -90.0:
                angle += 180.0
    else:
        pos = local
    if "\n" in text:
        raise ForgeError(
            f"{owner}: the silkscreen text {text!r} runs over several lines, "
            "which kforge cannot measure; split it into one text a line"
        )
    return _Text(
        text,
        pos,
        eff["size"],
        eff["thickness"],
        angle,
        eff["mirrored"],
        eff["h"],
        eff["v"],
        eff["italic"],
        eff["bold"],
    )


def _text_shapes(t: _Text) -> list:
    pen = t.pen()
    return [
        ("seg", (x0, y0), (x1, y1), pen)
        for x0, y0, x1, y1 in font.strokes(
            t.text,
            t.pos,
            t.size,
            t.thickness,
            t.angle,
            t.mirrored,
            t.h,
            t.v,
            t.italic,
        )
    ]


_SILK = ("F.SilkS", "B.SilkS")
_NOT_IN_BOX = ("Cmts.User", "Dwgs.User", "Eco1.User", "Eco2.User")
_DRAWINGS = ("fp_line", "fp_arc", "fp_circle", "fp_rect", "fp_poly", "fp_curve")


def _part(node: Node, names: dict[str, str], pcb: Path, lib_frame: bool) -> _Part:
    """A footprint as labels measures it. `lib_frame`: the file keeps the
    footprint's points and zones relative to it (KiCad 11), not on the
    board (KiCad 10)."""
    props = node.properties()
    ref = props.get("Reference", "")
    # (at X Y R) on KiCad 10, (transform (translate) (rotate)) on KiCad 11.
    x, y, rot = placement(node) or (0.0, 0.0, 0.0)
    pos = (lay._nm(x), lay._nm(y))
    owner = f"{pcb}: {ref or 'a footprint with no reference'}"
    if not ref:
        raise ForgeError(
            f"{owner} at ({x:g}, {y:g}) has no reference to label; give it one in KiCad"
        )
    if not font.supported(ref):
        raise ForgeError(
            f"{owner}: its reference has characters kforge cannot measure in "
            "KiCad's font (it knows printable ASCII only)"
        )
    uuid = node.first("uuid")
    layer = node.first("layer")
    attr = node.first("attr")
    pad_nodes = node.all("pad")
    fp = _Part(
        uuid=uuid.atom() if uuid is not None and uuid.atoms() else "",
        ref=ref,
        back=layer is not None and layer.atoms() == ["B.Cu"],
        pos=pos,
        rot=lay._normalize180(rot),
        out_of_bom=attr is not None and "exclude_from_bom" in attr.atoms(),
        pads=[lay._pad(p, names, owner) for p in pad_nodes],
        pad_nodes=pad_nodes,
        node=node,
        owner=owner,
    )
    if not fp.uuid:
        raise ForgeError(f"{owner} has no uuid; save the board in KiCad 9 or later")
    label = next(
        (p for p in node.all("property") if p.atoms()[:1] == ["Reference"]), None
    )
    if label is not None:
        eff = _effects(label, owner, "its reference")
        if _knocked_out(label):
            raise ForgeError(
                f"{owner}: its reference is knocked out, which kforge cannot "
                "measure; turn knockout off in its properties"
            )
        fp.italic = eff["italic"]
    private = node.first("private_layers")
    hidden = set(private.atoms()) if private is not None else set()
    box = (pos[0] - 250_000, pos[1] - 250_000, pos[0] + 250_000, pos[1] + 250_000)
    anything = bool(pad_nodes)
    for child in node.items:
        if not isinstance(child, Node):
            continue
        where = lay._layer(child)
        if child.head in _DRAWINGS:
            anything = True
            if child.head == "fp_curve":
                raise ForgeError(
                    f"{owner}: a Bezier curve on {where}, which kforge cannot "
                    "measure as KiCad does; draw it as lines and arcs"
                )
            drawn = _drawn(child, lambda p, fp=fp: _move(fp, p), fp.rot, owner)
            if drawn is None:
                continue
            if where not in hidden and where not in _NOT_IN_BOX:
                box = lay._merge(box, _drawn_box(drawn))
            if where in _SILK:
                fp.shapes += [(where, s) for s in _effective(drawn)]
        elif child.head == "fp_text":
            anything = True
            if where in _SILK:
                t = _text(child, fp, owner)
                if t is not None:
                    fp.shapes += [(where, s) for s in _text_shapes(t)]
        elif child.head in ("fp_text_box", "image", "table", "barcode"):
            raise ForgeError(
                f"{owner}: a {child.head.replace('fp_', '')} on {where}, which "
                "kforge cannot measure; take it out of the footprint"
            )
        elif child.head == "dimension":
            anything = True
            if where in _SILK:
                raise ForgeError(
                    f"{owner}: a dimension on {where}, which kforge cannot "
                    "measure; move it to a user layer"
                )
        elif child.head == "zone":
            anything = True
            polygon = child.first("polygon")
            pts = lay._pts(polygon, owner) if polygon is not None else []
            if lib_frame:
                pts = [_move(fp, q) for q in pts]
            if pts:
                box = lay._merge(box, lay._bbox(pts))
        elif child.head == "point":
            # PCB_POINT::GetBoundingBox: a square `size` across, 1 mm unless
            # given. It counts towards the box, not as a drawing.
            at = lay._xy(child, "at") or (0, 0)
            size = child.first("size")
            side = lay._nm(size.atom()) if size is not None else 1_000_000
            x, y = _move(fp, at) if lib_frame else at
            x, y = x - side // 2, y - side // 2
            box = lay._merge(box, (x, y, x + side, y + side))
    if not anything:
        raise ForgeError(
            f"{owner} has no pads and no drawings, and KiCad measures such a "
            "part by its text, which kforge does not; draw its outline"
        )
    for p in fp.pads:
        box = lay._merge(box, lay._pad_box(p, _move(fp, p.pos), p.angle, False))
    fp.box = box
    return fp


def _pad_shapes(fp: _Part, pad: lay._Pad, node: Node) -> list:
    """PAD::GetEffectiveShape on an outer copper layer."""
    words = node.atoms()
    kind = words[1] if len(words) > 1 else ""
    if (
        kind == "thru_hole"
        and _flag(node, "remove_unused_layers")
        and not _flag(node, "keep_end_layers")
    ):
        raise ForgeError(
            f"{pad.owner} leaves out its copper where nothing connects, which "
            "kforge cannot follow; keep its outer layers in its properties"
        )
    pos = _move(fp, pad.pos)
    angle = pad.angle
    centre = (
        lay._add(pos, lay._rotate(pad.offset, angle)) if pad.offset != (0, 0) else pos
    )
    sx, sy = pad.size
    shape = pad.shape
    if shape == "custom":
        shape = "rect" if pad.anchor == "rect" else "circle"
    out: list = []
    if shape == "circle" or (shape == "oval" and sx == sy):
        out.append(("circle", centre, sx // 2))
    elif shape == "oval":
        hw = min(sx // 2, sy // 2)
        hl = lay._rotate((sx // 2 - hw, sy // 2 - hw), angle)
        a = (centre[0] - hl[0], centre[1] - hl[1])
        b = (centre[0] + hl[0], centre[1] + hl[1])
        out.append(("seg", a, b, hw * 2))
    elif shape in ("rect", "roundrect", "trapezoid"):
        r = font.kiround(min(sx, sy) * pad.rratio) if shape == "roundrect" else 0
        hx, hy = sx // 2, sy // 2
        dx = dy = 0
        if r:
            hx, hy = hx - r, hy - r
            if hx < 100 and hy < 100:
                return [("circle", centre, r)]
        elif shape == "trapezoid":
            dx, dy = _cdiv(pad.delta[0], 2), _cdiv(pad.delta[1], 2)
        corners = [
            (-hx - dy, hy + dx),
            (hx + dy, hy - dx),
            (hx - dy, -hy + dx),
            (-hx + dy, -hy - dx),
        ]
        c = [lay._add(centre, lay._rotate(p, angle)) for p in corners]
        square = (c[0][1] == c[1][1] and c[1][0] == c[2][0] and c[2][1] == c[3][1]
                  and c[3][0] == c[0][0]) or (
                  c[0][0] == c[1][0] and c[1][1] == c[2][1] and c[2][0] == c[3][0]
                  and c[3][1] == c[0][1])  # fmt: skip
        if square:
            x0, x1 = sorted((c[0][0], c[2][0]))
            y0, y1 = sorted((c[0][1], c[2][1]))
            out.append(("rect", (x0, y0, x1, y1)))
        else:
            out.append(("simple", c))
        if r:
            out += [("seg", c[i], c[(i + 1) % 4], r * 2) for i in range(4)]
    else:
        raise ForgeError(
            f"{pad.owner}: a {pad.shape} pad, which kforge cannot measure; "
            "make it a rectangle with rounded corners"
        )
    if pad.shape == "custom":
        prims = node.first("primitives")
        for p in prims.items if prims is not None else []:
            if not isinstance(p, Node) or not p.head.startswith("gr_"):
                continue

            def place(q, angle=angle, centre=centre):
                return lay._add(centre, lay._rotate(q, angle))

            drawn = _drawn(p, place, angle, pad.owner)
            if drawn is not None:
                out += _effective(drawn)
    return out


@dataclass
class _Side:
    silk: str
    fab: str
    pads: _Shapes
    art: _Shapes
    owned: list[tuple[str, Box]]
    labels: list[Box] = field(default_factory=list)


def _board_sides(parts: list[_Part], root: Node, pcb: Path) -> dict[bool, _Side]:
    board_art: dict[str, list] = {s: [] for s in _SILK}
    for n in root.items:
        if not isinstance(n, Node):
            continue
        where = lay._layer(n) if n.first("layer") is not None else ""
        if where not in _SILK:
            continue
        owner = f"{pcb}: the board"
        if n.head in (
            "gr_line",
            "gr_arc",
            "gr_circle",
            "gr_rect",
            "gr_poly",
            "gr_curve",
        ):
            if n.head == "gr_curve":
                raise ForgeError(
                    f"{owner}: a Bezier curve on {where}, which kforge cannot "
                    "measure as KiCad does; draw it as lines and arcs"
                )
            drawn = _drawn(n, lambda p: p, 0.0, owner)
            if drawn is not None:
                board_art[where] += _effective(drawn)
        elif n.head == "gr_text":
            t = _text(n, None, owner)
            if t is not None:
                board_art[where] += _text_shapes(t)
        elif n.head in ("gr_text_box", "dimension", "image", "table", "barcode"):
            raise ForgeError(
                f"{owner}: a {n.head.replace('gr_', '')} on {where}, which kforge "
                "cannot measure; move it to a user layer while labelling"
            )
    sides = {}
    for back, silk, fab, copper in (
        (False, "F.SilkS", "F.Fab", "F.Cu"),
        (True, "B.SilkS", "B.Fab", "B.Cu"),
    ):
        pads, owned = [], []
        for fp in parts:
            for pad, node in zip(fp.pads, fp.pad_nodes, strict=True):
                if not pad.on(copper):
                    continue
                pads += _pad_shapes(fp, pad, node)
                owned.append(
                    (fp.ref, lay._pad_box(pad, _move(fp, pad.pos), pad.angle, False))
                )
        art = [s for fp in parts for where, s in fp.shapes if where == silk]
        sides[back] = _Side(
            silk, fab, _Shapes(pads), _Shapes(art + board_art[silk]), owned
        )
    return sides


# --- placing ---------------------------------------------------------------------------


def _label_box(
    ref: str, at: Point, angle: float, height: int, pen: int, italic: bool
) -> Box:
    """PCB_TEXT::GetBoundingBox of a centred label."""
    box = font.text_box(ref, at, (height, height), pen, "center", "center", italic)
    if angle == 0:
        return box
    pts = [lay._add(at, lay._rotate((x - at[0], y - at[1]), angle))
           for x, y in _corners(box)]  # fmt: skip
    return lay._bbox(pts)


def _centre(b: Box) -> Point:
    return b[0] + (b[2] - b[0]) // 2, b[1] + (b[3] - b[1]) // 2


def _spots(box: Box, lw: int, lh: int, gap: int):
    """Centres to try for a label lw by lh beside a part's box: above, below,
    left and right, sliding along each side, then one and two steps out."""
    cx, cy = _centre(box)
    for ring in range(3):
        out = gap + ring * STEP
        top = box[1] - out - lh // 2
        bottom = box[3] + out + lh // 2
        left = box[0] - out - lw // 2
        right = box[2] + out + lw // 2
        span_x = max((box[2] - box[0]) // 2, STEP)
        span_y = max((box[3] - box[1]) // 2, STEP)
        for k in range(5):
            for sign in (1, -1) if k else (1,):
                dx = sign * k * STEP
                if abs(dx) <= span_x + lw // 2:
                    yield cx + dx, top
                    yield cx + dx, bottom
                if abs(dx) <= span_y + lh // 2:
                    yield left, cy + dx
                    yield right, cy + dx


def plan_labels(
    pcb: Path,
    *,
    height_mm: float = 1.0,
    thickness_mm: float = 0.15,
    gap_mm: float = 0.15,
    edge_mm: float = 0.3,
) -> Plan:
    """Where each reference label goes: the first clear spot round its
    part, larger parts first and parts out of the BOM last, or its part's
    Fab layer when none is clear."""
    pcb = Path(pcb)
    height, thickness = lay._nm(height_mm), lay._nm(thickness_mm)
    gap, edge = lay._nm(gap_mm), lay._nm(edge_mm)
    if not MIN_SIZE <= height <= MAX_SIZE:
        raise ForgeError("a label's height must be between 0.001 and 250 mm")
    if thickness <= 0 or gap < 0 or edge < 0:
        raise ForgeError("a label's stroke must be wider than 0, its gaps 0 or more")
    root = parse_file(pcb)
    _check_version(root, pcb)
    pro = pcb.with_suffix(".kicad_pro")
    rules = load_project_rules(pro)[0] if pro.exists() else {}
    names = lay._net_names(root)
    version = root.first("version")
    lib_frame = (
        version is not None
        and version.atom().isdigit()
        and int(version.atom()) >= FIRST_FP_AFFINE_TRANSFORM
    )
    parts = [_part(n, names, pcb, lib_frame) for n in root.all("footprint")]
    outlines, holes = lay._board_region(
        root,
        [f for n in root.all("footprint") if (f := lay._footprint(n, names, pcb))],
        lay._nm(rules.get("max_error", 0.005)),
        pcb,
    )
    if not outlines:
        raise ForgeError(
            f"{pcb.name} has no closed outline on Edge.Cuts, and a label is kept "
            "inside the outline. Draw it first: kforge board sync --outline"
        )
    if len(outlines) > 1:
        raise ForgeError(
            f"{pcb.name} has {len(outlines)} separate board outlines, and kforge "
            "cannot tell which one KiCad keeps labels inside; label each board "
            "in a file of its own"
        )
    board = _Outline(outlines, holes)
    setup = root.first("setup")
    m = setup.first("pad_to_mask_clearance") if setup is not None else None
    mask = lay._nm(m.atom()) if m is not None and m.atoms() else 0
    pen = min(thickness, font.kiround(height * 0.25))
    order = sorted(
        parts,
        key=lambda fp: (
            fp.out_of_bom,
            -(fp.box[2] - fp.box[0]) * (fp.box[3] - fp.box[1]),
            fp.ref,
        ),
    )
    sides = _board_sides(order, root, pcb)

    def away(b: Box, x: int, y: int) -> float:
        dx = max(b[0] - x, 0, x - b[2])
        dy = max(b[1] - y, 0, y - b[3])
        return math.hypot(dx, dy)

    def its_own(b: Box, ref: str, side: _Side) -> bool:
        x, y = _centre(b)
        own = [away(p, x, y) for r, p in side.owned if r == ref]
        if not own:
            return True
        nearest = min(own)
        return all(away(p, x, y) >= nearest for r, p in side.owned if r != ref)

    def inside(b: Box) -> bool:
        x0, y0, x1, y1 = b
        n = 4
        for i in range(n + 1):
            for q in (
                (x0 + (x1 - x0) * i // n, y0), (x0 + (x1 - x0) * i // n, y1),
                (x0, y0 + (y1 - y0) * i // n), (x1, y0 + (y1 - y0) * i // n),
            ):  # fmt: skip
                if not board.contains(q) or board.near_rim(q, edge):
                    return False
        return True

    def clear(b: Box, side: _Side) -> bool:
        if not inside(b):
            return False
        if side.pads.hit(b, gap + mask):
            return False
        if side.art.hit(b, gap):
            return False
        grown = (b[0] - gap, b[1] - gap, b[2] + gap, b[3] + gap)
        return not any(
            grown[0] <= o[2]
            and o[0] <= grown[2]
            and grown[1] <= o[3]
            and o[1] <= grown[3]
            for o in side.labels
        )

    labels, fab, placed = [], [], 0
    for fp in order:
        side = sides[fp.back]
        body = fp.box
        done = None
        for deg in (0.0, 90.0):
            start = _label_box(fp.ref, _centre(body), deg, height, pen, fp.italic)
            lw, lh = start[2] - start[0], start[3] - start[1]
            for x, y in _spots(body, lw, lh, gap):
                b = _label_box(fp.ref, (int(x), int(y)), deg, height, pen, fp.italic)
                if clear(b, side) and its_own(b, fp.ref, side):
                    side.labels.append(b)
                    done = Placed(fp.uuid, fp.ref, side.silk, (int(x), int(y)), deg)
                    break
            if done:
                break
        if done is None:
            done = Placed(fp.uuid, fp.ref, side.fab, _centre(body), 0.0)
            fab.append(fp.ref)
        else:
            placed += 1
        labels.append(done)
    return Plan(labels, placed, sorted(fab))


def labels_on(pcb: Path) -> dict[str, tuple]:
    """Each footprint's reference label as the board file has it, by the
    footprint's uuid: (layer, centre on the board in nanometres, angle on
    the board, height, thickness, shown). What labels checks its backend
    did."""
    out = {}
    for node in parse_file(Path(pcb)).all("footprint"):
        uuid, placed = node.first("uuid"), placement(node)
        label = next(
            (p for p in node.all("property") if p.atoms()[:1] == ["Reference"]), None
        )
        if uuid is None or placed is None or label is None:
            continue
        at = label.first("at")
        if at is None or len(at.atoms()) < 2:
            continue
        x, y, rot = placed
        a = at.atoms()
        local = (lay._nm(a[0]), lay._nm(a[1]))
        centre = lay._add((lay._nm(x), lay._nm(y)), lay._rotate(local, rot))
        effects = label.first("effects")
        face = effects.first("font") if effects is not None else None
        size = face.first("size") if face is not None else None
        thick = face.first("thickness") if face is not None else None
        hide = label.first("hide")
        out[uuid.atom()] = (
            lay._layer(label),
            centre,
            (float(a[2]) if len(a) > 2 else 0.0) % 360.0,
            lay._nm(size.atoms()[1]) if size is not None else None,
            lay._nm(thick.atom()) if thick is not None else None,
            hide is None or hide.atoms() == ["no"],
        )
    return out
