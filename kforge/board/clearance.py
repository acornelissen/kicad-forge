"""What KiCad's DRC would say of new copper, read from the board file.

The board steps that add or grow copper (widen, and in time stitch,
fanout, fixvias and join) tested a candidate with pcbnew's HitTest at one
clearance of their own. This module answers without KiCad, for a
candidate track, what KiCad 10's DRC would:

  * The clearance KiCad requires between two items, as
    DRC_ENGINE::EvalRules (pcbnew/drc/drc_engine.cpp) resolves it: a pad's
    or its footprint's local clearance first, else the last matching
    custom rule of the board's .kicad_dru, else the larger net class
    clearance, raised to a zone's own clearance and to the board minimum.
    Hole clearance and copper-to-edge clearance the same way, from their
    own constraints.
  * Whether a shape breaks it, as the copper clearance, edge clearance
    and keepout checks test it (drc_test_provider_copper_clearance.cpp,
    _edge_clearance.cpp, _disallow.cpp): each item as the exact shapes
    KiCad collides (PAD::buildEffectiveShape, EDA_SHAPE::
    makeEffectiveShapes), measured with KiCad's own integer arithmetic
    (seg.cpp, shape_collisions.cpp, shape_rect.cpp, shape_line_chain.cpp,
    shape_arc.cpp, shape_poly_set.cpp), the DRC's 0.5 um epsilon taken
    off the clearance, and the two items asked in the order of their ids,
    as the DRC asks them.

Re-implemented from those files, not copied. What it cannot answer as
KiCad would is never answered "clear":

  * A .kicad_dru rule outside the condition language kforge.model.dru
    reads is refused when the board is read. A term kforge cannot settle
    for a pair (A.intersectsCourtyard on a track near the part) makes the
    answer "unsure", which a step takes as blocked.
  * Text drawn on copper, and drawings kforge does not draw (Bezier
    curves, rounded rectangles), are refused, as kforge.board.copper
    refuses them.
  * Where KiCad asks connectivity (a pad or via that drops its copper on
    layers nothing connects to), the copper is taken as there, and a net
    tie's pads are held clear like any other: both only ever stricter
    than KiCad.
  * KiCad's DRC tests no copper clearance of 0, not even for a short.
    kforge never lets copper touch another net's.

Zone fills are not obstacles: a step's board is refilled after it, and
the fill keeps its clearance from whatever is new. kforge's own pours
(zones named "kforge:pour:...") are: a track of another net in one cuts
the plane it is there to make, so the zone's outline is held clear.
"""

from __future__ import annotations

import fnmatch
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.board.copper import (
    _Board,
    _cdiv,
    _chamfer_corners,
    _filled,
    _moved,
    _normalize,
    _on,
    _pad_node,
    _pad_shape,
    _ratio,
    _rescale,
    _resize,
    _rot,
    _rot_about,
    _round_chamfered,
    _sin_cos,
    _sub,
    _vector_angle,
    _width,
    _xy,
    round_half_away,
)
from kforge.board.copper import _norm as _euclid
from kforge.board.layout import _arc_centre, _kiround, _nm, _pts
from kforge.model.dru import Constraint, matches, read_constraints
from kforge.model.from_pcb import _zones_in_footprint_frame, load_project_rules
from kforge.sexpr import Node

Point = tuple[int, int]
Box = tuple[int, int, int, int]

DRC_EPSILON = 500  # nm: ADVANCED_CFG m_DRCEpsilon, 0.0005 mm
MASK_NM = 50_000  # a via's hole keeps this much more than its radius off an SMD pad
POUR_PREFIX = "kforge:pour:"

# BOARD_DESIGN_SETTINGS' defaults (board_design_settings.h), for a project
# file that does not set them.
_DEFAULTS_MM = {
    "min_clearance": 0.0,
    "min_hole_clearance": 0.25,
    "min_copper_edge_clearance": 0.5,
    "min_hole_to_hole": 0.25,
    "min_track_width": 0.2,  # DEFAULT_TRACKMINWIDTH, board_design_settings_defaults.h
}

# The type a custom rule's A.Type names each item by (eda_item.cpp).
_TYPES = {"pad": "Pad", "track": "Track", "arc": "Track", "via": "Via",
          "shape": "Graphic", "zone": "Zone", "edge": "Graphic"}  # fmt: skip
_PAD_TYPES = {"thru_hole": "Through-hole", "smd": "SMD",
              "connect": "Edge connector", "np_thru_hole": "NPTH, mechanical"}  # fmt: skip


# --- KiCad's segment arithmetic (seg.cpp) --------------------------------------


def _sq(v: Point) -> int:
    return v[0] * v[0] + v[1] * v[1]


def _nearest(a: Point, b: Point, p: Point) -> Point:
    """SEG::NearestPoint: the point of a-b nearest p, rounded as KiCad
    rounds it."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    if length == 0:
        return a
    t = dx * (p[0] - a[0]) + dy * (p[1] - a[1])
    if t < 0:
        return a
    if t > length:
        return b
    return a[0] + _rescale(t, dx, length), a[1] + _rescale(t, dy, length)


def _point_sq(a: Point, b: Point, p: Point) -> int:
    """SEG::SquaredDistance( VECTOR2I )."""
    abx, aby = b[0] - a[0], b[1] - a[1]
    apx, apy = p[0] - a[0], p[1] - a[1]
    e = apx * abx + apy * aby
    if e <= 0:
        return apx * apx + apy * apy
    f = abx * abx + aby * aby
    if e >= f:
        return (p[0] - b[0]) ** 2 + (p[1] - b[1]) ** 2
    g = (apx * apx + apy * apy) - (float(e) * e) / f
    return 0 if g < 0 else round_half_away(g)


def _norm(v: Point) -> int:
    """VECTOR2I::EuclideanNorm, rounded as KiCad rounds it."""
    return round_half_away(math.hypot(v[0], v[1]))


def _cross(u: Point, v: Point) -> int:
    return u[0] * v[1] - u[1] * v[0]


def _intersects(a1: Point, b1: Point, a2: Point, b2: Point) -> bool:
    """SEG::Intersects: whether two segments share a point, ends and
    collinear overlaps included."""
    if (
        max(a1[0], b1[0]) < min(a2[0], b2[0])
        or max(a2[0], b2[0]) < min(a1[0], b1[0])
        or max(a1[1], b1[1]) < min(a2[1], b2[1])
        or max(a2[1], b2[1]) < min(a1[1], b1[1])
    ):
        return False
    d1 = (b1[0] - a1[0], b1[1] - a1[1])
    d2 = (b2[0] - a2[0], b2[1] - a2[1])
    off = (a2[0] - a1[0], a2[1] - a1[1])
    det = _cross(d2, d1)
    if det == 0:
        # Parallel: they meet only on one line, where the boxes overlapping
        # means the segments do.
        return _cross(d1, off) == 0
    p2 = _cross(d2, off)
    p1 = _cross(d1, off)
    if det > 0:
        return 0 <= p1 <= det and 0 <= p2 <= det
    return det <= p1 <= 0 and det <= p2 <= 0


def _seg_sq(a1: Point, b1: Point, a2: Point, b2: Point) -> int:
    """SEG::SquaredDistance( SEG ): 0 where they touch."""
    if a1 == b1:
        return _point_sq(a2, b2, a1)
    if a2 == b2:
        return _point_sq(a1, b1, a2)
    if _intersects(a1, b1, a2, b2):
        return 0
    return min(
        _sq(_sub(_nearest(a2, b2, a1), a1)),
        _sq(_sub(_nearest(a2, b2, b1), b1)),
        _sq(_sub(_nearest(a1, b1, a2), a2)),
        _sq(_sub(_nearest(a1, b1, b2), b2)),
    )


def _inside(ring: list[Point], p: Point) -> bool:
    """SHAPE_LINE_CHAIN_BASE::PointInside at no accuracy: an even-odd ray
    cast, as KiCad casts it."""
    inside = False
    n = len(ring)
    if n < 3:
        return False
    for i in range(n):
        p1, p2 = ring[i], ring[(i + 1) % n]
        dy = p2[1] - p1[1]
        if dy == 0:
            continue
        d = _rescale(p2[0] - p1[0], p[1] - p1[1], dy)
        if ((p1[1] >= p[1]) != (p2[1] >= p[1])) and (p[0] - p1[0] < d):
            inside = not inside
    return inside


# --- the shapes KiCad collides ---------------------------------------------------


@dataclass(frozen=True)
class Seg:
    """SHAPE_SEGMENT: a stroke of `width` from a to b; a hole is one too."""

    a: Point
    b: Point
    width: int

    def box(self) -> Box:
        h = (self.width + 1) // 2
        return (min(self.a[0], self.b[0]) - h, min(self.a[1], self.b[1]) - h,
                max(self.a[0], self.b[0]) + h, max(self.a[1], self.b[1]) + h)  # fmt: skip


@dataclass(frozen=True)
class Circle:
    c: Point
    r: int

    def box(self) -> Box:
        return (self.c[0] - self.r, self.c[1] - self.r,
                self.c[0] + self.r, self.c[1] + self.r)  # fmt: skip


@dataclass(frozen=True)
class Rect:
    """SHAPE_RECT, square on, no radius: its corner and size."""

    x: int
    y: int
    w: int
    h: int

    def box(self) -> Box:
        return self.x, self.y, self.x + self.w, self.y + self.h


@dataclass(frozen=True)
class Poly:
    """SHAPE_SIMPLE: one closed outline."""

    pts: tuple[Point, ...]

    def box(self) -> Box:
        xs = [p[0] for p in self.pts]
        ys = [p[1] for p in self.pts]
        return min(xs), min(ys), max(xs), max(ys)


@dataclass(frozen=True)
class Arc:
    """SHAPE_ARC: a stroke of `width` from start through mid to end about
    centre; start == end is a whole circle."""

    start: Point
    mid: Point
    end: Point
    centre: Point
    width: int

    @property
    def radius(self) -> float:
        return math.dist(self.centre, self.start)

    def box(self) -> Box:
        r = math.ceil(self.radius) + (self.width + 1) // 2
        c = self.centre
        return c[0] - r, c[1] - r, c[0] + r, c[1] + r


@dataclass(frozen=True)
class Area:
    """SHAPE_POLY_SET: outlines with their holes, as a zone has them."""

    polys: tuple[tuple[tuple[Point, ...], ...], ...]

    def box(self) -> Box:
        pts = [p for poly in self.polys for p in poly[0]]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return min(xs), min(ys), max(xs), max(ys)


Shape = Seg | Circle | Rect | Poly | Arc | Area


def _edges(pts) -> list[tuple[Point, Point]]:
    return [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]


def _angle(v) -> float:
    """EDA_ANGLE( VECTOR2D ).Normalize(): in [0, 360)."""
    return _normalize(_vector_angle(v[0], v[1]))


def _normalize180(deg: float) -> float:
    while deg <= -180.0:
        deg += 360.0
    while deg > 180.0:
        deg -= 360.0
    return deg


def _rot_double(p: Point, centre: Point, deg: float) -> tuple[float, float]:
    """RotatePoint on doubles (trigo.cpp), about centre."""
    x, y = p[0] - centre[0], p[1] - centre[1]
    a = _normalize(deg)
    if a == 90.0:
        x, y = y, -x
    elif a == 180.0:
        x, y = -x, -y
    elif a == 270.0:
        x, y = -y, x
    elif a != 0.0:
        sn, cs = _sin_cos(a)
        x, y = y * sn + x * cs, y * cs - x * sn
    return x + centre[0], y + centre[1]


def _shape_arc(centre: Point, start: Point, sweep: float, width: int) -> Arc:
    """SHAPE_ARC( centre, start, angle, width ): its mid and end turned from
    the start, rounded, and its own centre found again from the three."""
    mid = _rot_double(start, centre, -sweep / 2.0)
    end = _rot_double(start, centre, -sweep)
    m = (round_half_away(mid[0]), round_half_away(mid[1]))
    e = (round_half_away(end[0]), round_half_away(end[1]))
    return Arc(start, m, e, _arc_centre(start, m, e) or centre, width)


def _drawn_arc(s: Point, m: Point, e: Point, width: int) -> Arc | Seg:
    """A drawn arc as KiCad collides it: EDA_SHAPE::SetArcGeometry (which
    may swap its ends to its own winding), then makeEffectiveShapes."""
    centre = _arc_centre(s, m, e)
    if centre is None:
        return Seg(s, e, width)

    def sweep(a: Point, b: Point) -> float:
        a0 = _vector_angle(a[0] - centre[0], a[1] - centre[1])
        a1 = _vector_angle(b[0] - centre[0], b[1] - centre[1])
        if a1 == a0:
            a1 = a0 + 360.0
        while a1 < a0:
            a1 += 360.0
        return a1 - a0

    new_mid = _rot_about(s, centre, -sweep(s, e) / 2.0)
    if _sq(_sub(new_mid, m)) > _sq(_sub(new_mid, centre)):
        s, e = e, s
    return _shape_arc(centre, s, sweep(s, e), width)


def _track_arc(s: Point, m: Point, e: Point, width: int) -> Arc | Seg:
    """An arc track as KiCad collides it (PCB_ARC::GetEffectiveShape): the
    SHAPE_ARC through its three points as they are, or a segment where they
    lie nearly on a line."""
    centre = _arc_centre(s, m, e)
    if centre is None:
        return Seg(s, e, width)
    arc = Arc(s, m, e, centre, width)
    return Seg(s, e, width) if _effective_line(arc) else arc


def _arc_point(arc: Arc, p: Point, reach: int) -> bool:
    """SHAPE_ARC::Collide( VECTOR2I ): p within reach plus half the arc's
    width of it."""
    min_dist = reach + arc.width // 2
    c = arc.centre
    radius = arc.radius
    r = int(radius)  # CIRCLE keeps its radius as an int
    d = math.dist(c, p)
    dist = round_half_away(abs(d - r))
    if dist == 0:
        dist = round_half_away(radius - d)
    if arc.start != arc.end:
        sweep = _sweep(arc)
        start = _angle(_sub(arc.start, c))
        at = _normalize(_angle(_sub(p, c)) - start)
        end = _normalize(_angle(_sub(arc.end, c)) - start)
        if (sweep > 0 and at > end) or (sweep < 0 and at < end):
            dist = min(_euclid(*_sub(p, arc.start)), _euclid(*_sub(p, arc.end)))
    return dist <= min_dist


def _sweep(arc: Arc) -> float:
    """SHAPE_ARC::GetCentralAngle: from the start's angle to the end's, the
    way round the mid lies (SHAPE_ARC::IsCCW)."""
    if arc.start == arc.end:
        return 360.0
    c = arc.centre
    angle = _vector_angle(*_sub(arc.end, c)) - _vector_angle(*_sub(arc.start, c))
    if _cross(_sub(arc.end, arc.mid), _sub(arc.start, arc.mid)) > 0:
        return angle + 360.0 if angle < 0 else angle
    return angle - 360.0 if angle > 0 else angle


def _circle_hits(c: Point, r: int, a: Point, b: Point) -> list[Point]:
    """Where the segment a-b crosses the circle (CIRCLE::Intersect)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    fx, fy = a[0] - c[0], a[1] - c[1]
    qa = dx * dx + dy * dy
    if qa == 0:
        return []
    qb = 2 * (fx * dx + fy * dy)
    qc = fx * fx + fy * fy - r * r
    disc = qb * qb - 4 * qa * qc
    if disc < 0:
        return []
    root = math.sqrt(disc)
    out = []
    for t in ((-qb - root) / (2 * qa), (-qb + root) / (2 * qa)):
        if 0 <= t <= 1:
            out.append((_kiround(a[0] + t * dx), _kiround(a[1] + t * dy)))
    return out


def _arc_seg(arc: Arc, a: Point, b: Point, reach: int) -> bool:
    """SHAPE_ARC::Collide( SEG ): KiCad tries the points where the two may
    come nearest."""
    c = arc.centre
    radius = arc.radius
    r = int(radius)  # SHAPE_CIRCLE keeps its radius as an int
    # KiCad asks the signed sweep: only an arc turning one way takes this.
    if _sweep(arc) > 180.0 and _sq(_sub(arc.start, arc.end)) < reach * reach:
        inner = int(radius - reach) ** 2
        if _sq(_sub(a, c)) < inner and _sq(_sub(b, c)) < inner:
            return False
        near = _sq(_sub(_nearest(a, b, c), c))
        return near == 0 or near < (reach + r) ** 2
    pts = _circle_hits(c, r, a, b)
    pts += [_nearest(a, b, c), _nearest(a, b, arc.start), _nearest(a, b, arc.end), a, b]
    return any(_arc_point(arc, p, reach) for p in pts)


def _effective_line(arc: Arc) -> bool:
    """SHAPE_ARC::IsEffectiveLine: start, mid and end nearly in a line."""
    u, v = _sub(arc.mid, arc.start), _sub(arc.end, arc.mid)
    return abs(_cross(u, v)) <= 1 and u[0] * v[0] + u[1] * v[1] > 0


def _area_contains(area: Area, p: Point) -> bool:
    """SHAPE_POLY_SET::Contains at an accuracy of 1: inside an outline and
    not inside one of its holes."""
    for poly in area.polys:
        if _inside(list(poly[0]), p) and not any(_inside(list(h), p) for h in poly[1:]):
            return True
    return False


def collide(seg: Seg, other: Shape, clearance: int, first: bool = True) -> bool:
    """Whether `other` comes nearer the stroke `seg` than `clearance`, as
    KiCad's SHAPE::Collide answers for a segment against it
    (shape_collisions.cpp). Two strokes round their half widths each its
    own way, so it matters which KiCad asks first: with first=False, it
    asks `other` of `seg`."""
    a, b = seg.a, seg.b
    if isinstance(other, Seg):
        if first:
            reach = (seg.width + 1) // 2 + clearance + other.width // 2
        else:
            reach = (other.width + 1) // 2 + clearance + seg.width // 2
        d = _seg_sq(a, b, other.a, other.b)
        return d == 0 or d < reach * reach
    reach = clearance + seg.width // 2
    if isinstance(other, Circle):
        d = _sq(_sub(_nearest(a, b, other.c), other.c))
        return d == 0 or d < (reach + other.r) ** 2
    if isinstance(other, Rect):
        x0, y0, x1, y1 = other.box()
        for p in (a, b):
            if x0 <= p[0] <= x1 and y0 <= p[1] <= y1:
                return True
        corners = [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]
        d = min(_seg_sq(p, q, a, b) for p, q in _edges(corners))
        return d == 0 or d < reach * reach
    if isinstance(other, Poly):
        if _inside(list(other.pts), a):
            return True
        d = min(_seg_sq(p, q, a, b) for p, q in _edges(other.pts))
        return d == 0 or d < reach * reach
    if isinstance(other, Arc):
        if other.start != other.end and _effective_line(other):
            return collide(
                seg, Seg(other.start, other.end, other.width), clearance, first
            )
        return _arc_seg(other, a, b, reach)
    if isinstance(other, Area):
        if _area_contains(other, a) and _area_contains(other, b):
            return True
        d = min(
            _seg_sq(p, q, a, b)
            for poly in other.polys
            for ring in poly
            for p, q in _edges(ring)
        )
        return d == 0 or d < reach * reach
    raise TypeError(other)


def _slice_contains(arc: Arc, p: Point) -> bool:
    """SHAPE_ARC::sliceContainsPoint: whether p lies within the arc's
    sweep, seen from its centre."""
    c = arc.centre
    sa = _angle(_sub(arc.start, c))
    ca = _sweep(arc)
    ea = sa + ca
    phi = _angle(_sub(p, c))
    if ca >= 0:
        while phi < sa:
            phi += 360.0
        return sa <= phi <= ea
    while phi > sa:
        phi -= 360.0
    return ea <= phi <= sa


def _circle_nearest(c: Point, r: int, p: Point) -> Point:
    """CIRCLE::NearestPoint: the point of the circle's rim nearest p."""
    v = _sub(p, c)
    if v == (0, 0):
        v = (1, 0)
    return _moved(_resize(v, r), c)


def _circles_meet(c1: Point, r1: int, c2: Point, r2: int) -> list[Point]:
    """CIRCLE::Intersect( CIRCLE ): where two rims cross."""
    v = _sub(c2, c1)
    d = _euclid(v[0], v[1])
    if d > r1 + r2 or d < abs(r1 - r2) or d == 0:
        return []
    x = _cdiv(d * d + r1 * r1 - r2 * r2, 2 * d)
    rest = r1 * r1 - x * x
    if rest < 0:
        return []
    y = round_half_away(math.sqrt(rest))
    turn = -_vector_angle(v[0], v[1])
    out = [_moved(_rot((x, y), turn), c1)]
    if y != 0:
        out.append(_moved(_rot((x, -y), turn), c1))
    return out


def _arc_circle(arc: Arc, circle: Circle, clearance: int) -> bool:
    """Collide( SHAPE_ARC, SHAPE_CIRCLE ) through SHAPE_ARC::NearestPoints:
    KiCad measures from the arc to the circle's rim."""
    if arc.start != arc.end and _effective_line(arc):
        return collide(Seg(arc.start, arc.end, arc.width), circle, clearance)
    r = int(arc.radius)  # CIRCLE keeps its radius as an int
    if arc.centre == circle.c and arc.radius == circle.r:
        return True
    for p in _circles_meet(arc.centre, r, circle.c, circle.r):
        if _slice_contains(arc, p):
            return True
    best = None
    for p in (arc.start, arc.end, _circle_nearest(arc.centre, r, circle.c)):
        if _slice_contains(arc, p):
            q = _circle_nearest(circle.c, circle.r, p)
            d = _sq(_sub(p, q))
            if best is None or d < best[0]:
                best = (d, p, q)
    if best is None:
        return False
    d, p, q = best
    half = arc.width // 2
    p = _moved(p, _resize(_sub(q, p), half))
    d = 0 if d < half * half else _sq(_sub(p, q))
    return d == 0 or d < clearance * clearance


def collide_circle(circle: Circle, other: Shape, clearance: int) -> bool:
    """Whether `other` comes nearer the circle than `clearance`, as KiCad's
    SHAPE::Collide answers for a SHAPE_CIRCLE against it
    (shape_collisions.cpp, shape_poly_set.cpp). Every case is the same
    asked either way round."""
    c, r = circle.c, circle.r
    reach = clearance + r
    if isinstance(other, Seg):
        return collide(other, circle, clearance)
    if isinstance(other, Circle):
        d = _sq(_sub(other.c, c))
        return d == 0 or d < (reach + other.r) ** 2
    if isinstance(other, Rect):
        x0, y0, x1, y1 = other.box()
        if x0 <= c[0] <= x1 and y0 <= c[1] <= y1:
            return True
        corners = [(x0, y0), (x0, y1), (x1, y1), (x1, y0)]
        d = min(_sq(_sub(_nearest(p, q, c), c)) for p, q in _edges(corners))
        return d == 0 or d < reach * reach
    if isinstance(other, Poly):
        if _inside(list(other.pts), c):
            return True
        d = min(_sq(_sub(_nearest(p, q, c), c)) for p, q in _edges(other.pts))
        return d == 0 or d < reach * reach
    if isinstance(other, Arc):
        return _arc_circle(other, circle, clearance)
    if isinstance(other, Area):
        if _area_contains(other, c):
            return True
        d = min(
            _point_sq(p, q, c)
            for poly in other.polys
            for ring in poly
            for p, q in _edges(ring)
        )
        return d == 0 or d < reach * reach
    raise TypeError(other)


def _boxes_meet(p: Box, q: Box, by: int = 0) -> bool:
    return (
        p[0] - by <= q[2]
        and q[0] <= p[2] + by
        and p[1] - by <= q[3]
        and q[1] <= p[3] + by
    )


# --- what the rules read of an item ----------------------------------------------


@dataclass(eq=False)  # each item is itself, however alike two are
class Item:
    """One thing on the board as KiCad's checks see it.

    `shapes` is its copper where it flashes; `flashes` the copper layers it
    does (None: every layer in `layers`); `hole` its drilled hole, if any.
    The rest is what a rule asks of it."""

    kind: str  # "pad", "track", "arc", "via", "shape", "zone", "edge"
    name: str  # as a report names it: "R1:2", "track of GND"
    layers: frozenset[str]
    shapes: list[Shape]
    box: Box
    net: str = ""
    netclass: str | None = None
    connected: bool = True  # BOARD_CONNECTED_ITEM::IsConnected
    footprint: str | None = None
    pad_type: str | None = None
    hole: Seg | None = None
    flashes: frozenset[str] | None = None
    npth: bool = False
    override: int | None = None  # GetClearanceOverrides
    local: int | None = None  # GetLocalClearance
    uuid: str = ""
    node: Node | None = field(default=None, repr=False)
    source: tuple | None = field(default=None, repr=False)  # a pad's (footprint, pad)

    @property
    def type(self) -> str:
        return _TYPES[self.kind]

    def in_courtyard(self, pattern: str) -> bool | None:
        return None


@dataclass
class Track:
    """A candidate: a straight track of `net` on `layer`."""

    a: Point
    b: Point
    width: int
    layer: str
    net: str
    netclass: str | None = None
    courtyards: dict[str, Box] = field(default_factory=dict, repr=False)
    # The track's own id where it has one: which of two items KiCad's DRC
    # asks first follows their ids. None for a track not yet made.
    uuid: str | None = None

    kind = "track"
    connected = True
    footprint = None
    pad_type = None
    override = None
    local = None

    @property
    def type(self) -> str:
        return "Track"

    @property
    def seg(self) -> Seg:
        return Seg(self.a, self.b, self.width)

    def in_courtyard(self, pattern: str) -> bool | None:
        """A.intersectsCourtyard: False when no matching part's courtyard
        box comes near the track (KiCad's own first test); otherwise kforge
        does not tell."""
        box = self.seg.box()
        for ref, crt in self.courtyards.items():
            if fnmatch.fnmatchcase(ref.lower(), pattern.lower()) and _boxes_meet(
                box, crt
            ):
                return None
        return False


@dataclass
class Via:
    """A candidate: a through via of `net` at `at`, `width` across its
    ring and `drill` across its hole, on the copper layers `layers`, with
    copper on those of `flashes` (PCB_VIA::FlashLayer) and only its hole on
    the rest."""

    at: Point
    width: int
    drill: int
    net: str
    layers: tuple[str, ...]
    flashes: frozenset[str]
    netclass: str | None = None
    courtyards: dict[str, Box] = field(default_factory=dict, repr=False)
    uuid: str | None = None

    kind = "via"
    connected = True
    footprint = None
    pad_type = None
    override = None
    local = None

    @property
    def type(self) -> str:
        return "Via"

    @property
    def hole(self) -> Seg:
        """PCB_VIA::GetEffectiveHoleShape."""
        return Seg(self.at, self.at, self.drill)

    def shape(self, layer: str) -> Circle:
        """PCB_VIA::GetEffectiveShape on a layer: the ring where it
        flashes, else its hole as a circle."""
        if layer in self.flashes:
            return Circle(self.at, self.width // 2)
        return Circle(self.at, self.drill // 2)

    def box(self) -> Box:
        return Circle(self.at, max(self.width, self.drill) // 2).box()

    def in_courtyard(self, pattern: str) -> bool | None:
        """As Track.in_courtyard: False when no matching part's courtyard
        box comes near the via; otherwise kforge does not tell."""
        box = self.box()
        for ref, crt in self.courtyards.items():
            if fnmatch.fnmatchcase(ref.lower(), pattern.lower()) and _boxes_meet(
                box, crt
            ):
                return None
        return False


@dataclass(frozen=True)
class Gap:
    """A clearance KiCad would require: least and most, equal unless a rule
    kforge cannot settle might apply, and what sets it."""

    lo: int
    hi: int
    why: str


class Unsure(Exception):
    """A rule kforge cannot settle decides the answer."""


# --- the rules ---------------------------------------------------------------------


class Rules:
    """A board's clearance rules: its setup, its net classes and its
    .kicad_dru, resolved per pair as DRC_ENGINE::EvalRules does."""

    def __init__(self, pcb: Path):
        pro = pcb.with_suffix(".kicad_pro")
        rules = load_project_rules(pro)[0] if pro.exists() else {}

        def nm(key: str) -> int:
            return round(rules.get(key, _DEFAULTS_MM[key]) * 1e6)

        self.min_clearance = nm("min_clearance")
        self.min_hole = nm("min_hole_clearance")
        self.min_edge = nm("min_copper_edge_clearance")
        self.min_hole_to_hole = nm("min_hole_to_hole")
        # The board setup's track width constraint (drc_engine.cpp).
        self.min_track = nm("min_track_width")
        # Each class's clearance (None where it sets none) and priority.
        self.classes: dict[str, tuple[int | None, int]] = {}
        # Each class's via (diameter, drill), None where it sets none.
        self.class_vias: dict[str, tuple[int | None, int | None]] = {}
        # Each class's microvia (diameter, drill), None where it sets none.
        self.class_microvias: dict[str, tuple[int | None, int | None]] = {}
        # Each class's track width, None where it sets none.
        self.class_tracks: dict[str, int | None] = {}
        self._assigned: dict[str, list[str]] = {}
        self._patterns: list[tuple[str, str]] = []
        if pro.exists():
            self._read_classes(pro)
        self.classes.setdefault("Default", (200_000, 2**31 - 1))  # NETCLASS's
        dru = pcb.with_suffix(".kicad_dru")
        self.custom: list[Constraint] = (
            read_constraints(dru.read_text()) if dru.is_file() else []
        )
        self._of: dict[str, tuple[str, int]] = {}

    def _read_classes(self, pro: Path) -> None:
        settings = json.loads(pro.read_text()).get("net_settings", {})

        def nm(c, key):
            mm = c.get(key)
            return None if mm is None else round(float(mm) * 1e6)

        for c in settings.get("classes", []):
            self.classes[c.get("name", "")] = (
                nm(c, "clearance"),
                int(c.get("priority", 0)),
            )
            self.class_vias[c.get("name", "")] = (
                nm(c, "via_diameter"),
                nm(c, "via_drill"),
            )
            self.class_microvias[c.get("name", "")] = (
                nm(c, "microvia_diameter"),
                nm(c, "microvia_drill"),
            )
            self.class_tracks[c.get("name", "")] = nm(c, "track_width")
        for net, cls in (settings.get("netclass_assignments") or {}).items():
            self._assigned[net] = cls if isinstance(cls, list) else [cls]
        self._patterns = [
            (p.get("pattern", ""), p.get("netclass", "Default"))
            for p in settings.get("netclass_patterns") or []
        ]

    def _classes_of(self, net: str) -> list[str]:
        """The classes a net is in, by priority, as
        NET_SETTINGS::GetEffectiveNetClass gathers them; Default if none."""
        found = []
        if net:
            found = list(self._assigned.get(net, []))
            found += [c for p, c in self._patterns if fnmatch.fnmatchcase(net, p)]
        found = [c for c in dict.fromkeys(found) if c in self.classes] or ["Default"]
        found.sort(key=lambda c: self.classes[c][1])
        return found

    def via_size(self, net: str) -> tuple[int, int]:
        """The via (diameter, drill) of the net's effective class: each
        from the first class by priority that sets it, else Default's,
        else NETCLASS's own 0.6/0.3 mm."""
        order = [*self._classes_of(net), "Default"]
        sizes = [self.class_vias.get(c, (None, None)) for c in order]
        width = next((w for w, _ in sizes if w is not None), 600_000)
        drill = next((d for _, d in sizes if d is not None), 300_000)
        return width, drill

    def microvia_size(self, net: str) -> tuple[int, int]:
        """The microvia (diameter, drill) of the net's effective class, as
        via_size finds its via, else NETCLASS's own 0.3/0.1 mm
        (netclass.cpp, DEFAULT_UVIA_DIAMETER and DEFAULT_UVIA_DRILL)."""
        order = [*self._classes_of(net), "Default"]
        sizes = [self.class_microvias.get(c, (None, None)) for c in order]
        width = next((w for w, _ in sizes if w is not None), 300_000)
        drill = next((d for _, d in sizes if d is not None), 100_000)
        return width, drill

    def track_width(self, net: str) -> int:
        """The track width of the net's effective class: from the first
        class by priority that sets one, else Default's, else NETCLASS's
        own 0.2 mm (netclass.cpp, DEFAULT_TRACK_WIDTH)."""
        order = [*self._classes_of(net), "Default"]
        widths = (self.class_tracks.get(c) for c in order)
        return next((w for w in widths if w is not None), 200_000)

    def netclass(self, net: str) -> tuple[str, int]:
        """A net's effective class and its clearance, as
        NET_SETTINGS::GetEffectiveNetClass makes it: every class the net is
        assigned or matches by pattern, else Default; the clearance of the
        first by priority that sets one, else Default's. The name is the
        class a rule's A.NetClass compares, the first by priority."""
        if net in self._of:
            return self._of[net]
        found = self._classes_of(net)
        gaps = [self.classes[c][0] for c in found + ["Default"]]
        gap = (
            next(g for g in gaps if g is not None)
            if any(g is not None for g in gaps)
            else 0
        )
        self._of[net] = (found[0], gap)
        return self._of[net]

    def _class_gap(self, x) -> int:
        if not x.connected:
            return 0
        return self.netclass(x.net)[1]

    def _custom(self, kind: str, a, b, layer: str | None) -> tuple[set, list[str]]:
        """The minimums the custom rules of `kind` may set for the pair:
        None among them where no rule may match. The last that matches
        wins, as KiCad applies them in file order."""
        outcomes: set = {None}
        names: list[str] = []
        for c in self.custom:
            if c.kind != kind or not c.applies_on(layer):
                continue
            m = matches(c.test, a, b)
            if m is True:
                outcomes, names = {c.min_nm}, [c.rule]
            elif m is None:
                outcomes.add(c.min_nm)
                names.append(c.rule)
        return outcomes, names

    def clearance(self, a, b, layer: str) -> Gap:
        """The copper clearance KiCad requires between a and b on layer."""
        copper = a.kind != "edge" and b.kind != "edge"
        over = [x.override for x in (a, b) if x.connected and x.override is not None]
        if over and max(over):
            return _gap({max(max(over), self.min_clearance)}, "local override")
        outcomes, names = (
            self._custom("clearance", a, b, layer) if copper else ({None}, [])
        )
        values = set()
        for o in outcomes:
            if o is not None:
                values.add(o)
                continue
            gap = max(self._class_gap(a), self._class_gap(b))
            for x in (a, b):
                if x.connected and x.local is not None:
                    gap = max(gap, x.local)
            if copper:
                gap = max(gap, self.min_clearance)
            values.add(gap)
        return _gap(values, ", ".join(names) or "net classes")

    def hole_clearance(self, owner: Item | Via, a, layer: str) -> Gap:
        """The clearance KiCad requires between owner's hole and a."""
        over = [
            x.override for x in (owner, a) if x.connected and x.override is not None
        ]
        if over and max(over):
            return _gap({max(max(over), self.min_hole)}, "local override")
        outcomes, names = self._custom("hole_clearance", owner, a, layer)
        values = {self.min_hole if o is None else o for o in outcomes}
        return _gap(values, ", ".join(names) or "board setup")

    def edge(self, edge: Item, a) -> Gap:
        """The copper-to-edge clearance KiCad requires of a from edge."""
        outcomes, names = self._custom("edge_clearance", edge, a, None)
        values = {self.min_edge if o is None else o for o in outcomes}
        return _gap(values, ", ".join(names) or "board setup")

    def hole_to_hole(self, a, b) -> Gap:
        """The web KiCad requires between a's drilled hole and b's
        (DRC_TEST_PROVIDER_HOLE_TO_HOLE): holes pierce every layer."""
        outcomes, names = self._custom("hole_to_hole", a, b, None)
        values = {self.min_hole_to_hole if o is None else o for o in outcomes}
        return _gap(values, ", ".join(names) or "board setup")

    def physical(self, kind: str, a, b, layer: str) -> Gap | None:
        """A physical clearance a custom rule may set, or None."""
        outcomes, names = self._custom(kind, a, b, layer)
        values = {o for o in outcomes if o is not None}
        if not values:
            return None
        lo = 0 if None in outcomes else min(values)
        return Gap(lo, max(values), ", ".join(names))

    def reach(self) -> int:
        """The most any rule asks, for how far to look."""
        most = [self.min_clearance, self.min_hole, self.min_edge, self.min_hole_to_hole]
        most += [g for g, _ in self.classes.values() if g is not None]
        most += [c.min_nm for c in self.custom]
        return max(most)


def _gap(values: set, why: str) -> Gap:
    return Gap(min(values), max(values), why)


# --- the board -----------------------------------------------------------------------


class Copper:
    """A board's copper, edges and keepouts, as kforge's steps ask of them
    whether new copper fits."""

    def __init__(self, pcb: Path):
        self.pcb = Path(pcb)
        board = _Board(self.pcb)
        self.board = board
        self.rules = Rules(self.pcb)
        self.items: list[Item] = []
        self.edges: list[Item] = []
        # Rule areas: their layers, outline, name, and what they forbid
        # ("tracks", "vias").
        self.keepouts: list[tuple[frozenset[str], Area, str, frozenset[str]]] = []
        # The board's outline as drawn on Edge.Cuts, for whether a point is
        # on the board.
        self.outline: list[Shape] = []
        self.pours: list[Item] = []
        # Every copper zone, with the narrowest fill it keeps (min_thickness).
        self.fills: list[tuple[Item, int]] = []
        self.courtyards: dict[str, Box] = {}
        self._frame = _zones_in_footprint_frame(board.root)
        self._read()
        for item in self.items + [z for z, _ in self.fills]:
            if item.connected:
                item.netclass = self.rules.netclass(item.net)[0]
        self._grid: dict[str, dict[tuple[int, int], list[Item]]] = {}
        # Each item's place in the board's own order, which near keeps.
        self._seq: dict[int, int] = {}
        for item in self.items:
            self._index(item)
        self.reach = self.rules.reach()

    # --- reading

    def _read(self) -> None:
        b = self.board
        root = b.root
        if any(
            isinstance(n, Node) and n.head in ("gr_text", "gr_text_box", "dimension")
            and _copper_layer(n)
            for n in root.items
        ):  # fmt: skip
            raise ForgeError(
                f"{self.pcb}: text on a copper layer, which kforge does not draw "
                "as KiCad does; move it off copper"
            )
        for node in b.tracks():
            self.items.append(self._routed(node))
        for fp in b.footprints:
            self._footprint(fp)
        for node in root.items:
            if not isinstance(node, Node) or not node.head.startswith("gr_"):
                continue
            layer = _copper_layer(node)
            if layer:
                self.items.append(self._drawing(node, lambda p: p, None, layer, True))
            elif _layer_of(node) in ("Edge.Cuts", "Margin"):
                self.edges += self._edge(node, lambda p: p, None)
        for zone in root.all("zone"):
            self._zone(zone, None, lambda p: p)

    def _routed(self, node: Node) -> Item:
        b = self.board
        net = b.net(node)
        uuid = _uuid(node)
        if node.head == "via":
            _refuse_machined(node, f"{self.pcb}: the via at {b.where(node)}")
            at = _xy(node, "at") or (0, 0)
            size, drill = node.first("size"), node.first("drill")
            width = _nm(size.atom()) if size is not None and size.atoms() else 0
            hole = _nm(drill.atom()) if drill is not None and drill.atoms() else 0
            b.via_ring(node, 0, False)  # refuses a per-layer padstack
            layers = frozenset(n for n in b.order if b.via_on(node, n))
            flashes = []
            for n in layers:
                try:
                    if b.via_flashes(node, n):
                        flashes.append(n)
                except ForgeError:
                    flashes.append(n)  # KiCad asks connectivity: take it as there
            circle = Circle(at, width // 2)
            return Item(
                "via", f"via of {net or 'no net'}", layers, [circle], _union_box(circle.box()),
                net=net, hole=Seg(at, at, hole), flashes=frozenset(flashes),
                uuid=uuid, node=node,
            )  # fmt: skip
        layer = _layer_of(node)
        s, e = _xy(node, "start") or (0, 0), _xy(node, "end") or (0, 0)
        w = node.first("width")
        width = _nm(w.atom()) if w is not None and w.atoms() else 0
        if node.head == "arc":
            shape: Shape = _track_arc(s, _xy(node, "mid") or s, e, width)
            kind = "arc"
        else:
            shape = Seg(s, e, width)
            kind = "track"
        return Item(
            kind, f"track of {net or 'no net'}", frozenset([layer]), [shape], shape.box(),
            net=net, uuid=uuid, node=node,
        )  # fmt: skip

    def _footprint(self, fp) -> None:
        b = self.board
        local = _local(fp.node)

        def move(p, fp=fp):
            return _moved(_rot(p, fp.rot), fp.pos)

        for pad in fp.pads:
            self.items.append(self._pad(fp, pad, local))
            node = _pad_node(pad)
            oval, dx, dy = pad.drill
            if node.atoms()[1:2] == ["np_thru_hole"] and oval and dx != dy:
                hole = self.items[-1].hole
                if hole is not None:
                    self.edges.append(
                        Item("pad", f"{fp.ref}:{pad.number} slot", frozenset(),
                             [hole], hole.box(), connected=False, footprint=fp.ref,
                             pad_type="NPTH, mechanical")
                    )  # fmt: skip
        for node in fp.node.items:
            if not isinstance(node, Node):
                continue
            if node.head in ("fp_text", "fp_text_box", "property") and _copper_layer(
                node
            ):
                hidden = node.first("hide")
                if (
                    node.head != "property"
                    or hidden is None
                    or hidden.atoms() != ["yes"]
                ):
                    raise ForgeError(
                        f"{fp.owner}: text on a copper layer, which kforge does "
                        "not draw as KiCad does; move it off copper"
                    )
            if not node.head.startswith("fp_"):
                continue
            layer = _copper_layer(node)
            if layer:
                self.items.append(self._drawing(node, move, fp.ref, layer, False))
            elif _layer_of(node) in ("Edge.Cuts", "Margin"):
                self.edges += self._edge(node, move, fp.ref)
        for zone in fp.node.all("zone"):
            self._zone(zone, fp.ref, move if self._frame else (lambda p: p))
        crt = [
            p
            for side in ("F.CrtYd", "B.CrtYd")
            for n in fp.drawings(side)
            for p in _drawing_points(n, move)
        ]
        if crt:
            self.courtyards[fp.ref] = _points_box(crt)
        del b

    def _pad(self, fp, pad, fp_local: int | None) -> Item:
        b = self.board
        node = _pad_node(pad)
        _refuse_machined(node, pad.owner)
        kind = node.atom(1) if len(node.atoms()) > 1 else ""
        pos = _moved(fp.pos, _rot(pad.pos, fp.rot))
        layers = frozenset(n for n in b.order if _on(pad.layers, n, b.order))
        oval, dx, dy = pad.drill
        hole = None
        if dx > 0:
            half_w = min(dx // 2, dy // 2) if oval else dx // 2
            hl = (
                _rot((dx // 2 - half_w, dy // 2 - half_w), pad.angle)
                if oval
                else (0, 0)
            )
            hole = Seg(_sub(pos, hl), _moved(pos, hl), half_w * 2)
            layers = frozenset(b.order)  # a hole pierces every copper layer
        flashes = []
        for n in layers:
            try:
                if b.pad_flashes(pad, n):
                    flashes.append(n)
            except ForgeError:
                flashes.append(n)  # KiCad asks connectivity: take it as there
        shapes = _pad_shapes(b, pad, pos)
        box = _union_box(*(s.box() for s in shapes), *([hole.box()] if hole else []))
        own = _local(node)
        return Item(
            "pad", f"{fp.ref}:{pad.number}", layers, shapes, box,
            net=pad.net, footprint=fp.ref, pad_type=_PAD_TYPES.get(kind, kind),
            hole=hole, flashes=frozenset(flashes), npth=kind == "np_thru_hole",
            override=own if own is not None else fp_local, local=own,
            uuid=_uuid(node), node=node, source=(fp, pad),
        )  # fmt: skip

    def _drawing(
        self, node: Node, move, ref: str | None, layer: str, board: bool
    ) -> Item:
        owner = f"{self.pcb}: {ref}" if ref else f"{self.pcb}: the board"
        shapes = _effective(node, move, owner, edge=False)
        net = self.board.net(node) if board else ""
        return Item(
            "shape", f"copper of {ref}" if ref else f"copper of {net or 'no net'}",
            frozenset([layer]), shapes, _union_box(*(s.box() for s in shapes)),
            net=net, connected=board, footprint=ref, uuid=_uuid(node), node=node,
        )  # fmt: skip

    def _edge(self, node: Node, move, ref: str | None) -> list[Item]:
        owner = f"{self.pcb}: {ref}" if ref else f"{self.pcb}: the board"
        shapes = _effective(node, move, owner, edge=_layer_of(node) == "Edge.Cuts")
        if _layer_of(node) == "Edge.Cuts":
            self.outline += shapes
        return [
            Item("edge", "the board edge", frozenset(), [s], s.box(), connected=False,
                 footprint=ref, uuid=_uuid(node))
            for s in shapes
        ]  # fmt: skip

    def _zone(self, zone: Node, ref: str | None, move) -> None:
        b = self.board
        lays = zone.first("layers") or zone.first("layer")
        names = lays.atoms() if lays is not None else []
        layers = frozenset(n for n in b.order if _on(names, n, b.order))
        if not layers:
            return
        # The first (polygon ...) is the outline, any more its holes
        # (ZONE::AddPolygon, as the board parser reads them).
        rings = []
        for poly in zone.all("polygon"):
            pts = tuple(move(p) for p in _pts(poly, f"{self.pcb}: a zone"))
            if len(pts) >= 3:
                rings.append(pts)
        if not rings:
            return
        area = Area((tuple(rings),))
        keepout = zone.first("keepout")
        if keepout is not None:
            forbids = frozenset(
                kind
                for kind in ("tracks", "vias")
                if (k := keepout.first(kind)) is not None
                and k.atoms() == ["not_allowed"]
            )
            if forbids:
                name = zone.first("name")
                what = name.atom() if name is not None and name.atoms() else "(unnamed)"
                self.keepouts.append((layers, area, f"rule area {what}", forbids))
            return
        net = b.net(zone)
        connect = zone.first("connect_pads")
        clr = connect.first("clearance") if connect is not None else None
        item = Item(
            "zone", f"pour of {net}", layers, [area], area.box(), net=net,
            footprint=ref, local=_nm(clr.atom()) if clr is not None and clr.atoms() else 0,
            uuid=_uuid(zone),
        )  # fmt: skip
        thick = zone.first("min_thickness")
        self.fills.append((item, _nm(thick.atom()) if thick is not None else 0))
        name = zone.first("name")
        if name is not None and name.atoms() and name.atom().startswith(POUR_PREFIX):
            self.pours.append(item)

    # --- the index

    _CELL = 1_000_000

    def _cells(self, box: Box):
        c = self._CELL
        for gx in range(box[0] // c, box[2] // c + 1):
            for gy in range(box[1] // c, box[3] // c + 1):
                yield gx, gy

    def _index(self, item: Item) -> None:
        self._seq[id(item)] = len(self._seq)
        for layer in item.layers:
            grid = self._grid.setdefault(layer, {})
            for cell in self._cells(item.box):
                grid.setdefault(cell, []).append(item)

    def _unindex(self, item: Item) -> None:
        del self._seq[id(item)]
        for layer in item.layers:
            grid = self._grid.get(layer, {})
            for cell in self._cells(item.box):
                if item in grid.get(cell, []):
                    grid[cell].remove(item)

    def near(self, box: Box, layer: str) -> list[Item]:
        """The items on layer whose box comes within `reach` of box, each
        once, in the order they were read."""
        grid = self._grid.get(layer, {})
        grown = (box[0] - self.reach, box[1] - self.reach,
                 box[2] + self.reach, box[3] + self.reach)  # fmt: skip
        seen: dict[int, Item] = {}
        for cell in self._cells(grown):
            for item in grid.get(cell, []):
                seen.setdefault(id(item), item)
        return sorted(seen.values(), key=lambda i: self._seq[id(i)])

    def replace(self, old: Item | None, new: Item | None) -> None:
        """Change the board as a step does: old taken out, new put in."""
        if old is not None:
            self._unindex(old)
            self.items.remove(old)
        if new is not None:
            self.items.append(new)
            self._index(new)

    def track_item(self, t: Track, uuid: str = "", node: Node | None = None) -> Item:
        """The candidate as an item on the board, for replace."""
        seg = t.seg
        return Item("track", f"track of {t.net or 'no net'}", frozenset([t.layer]),
                    [seg], seg.box(), net=t.net, netclass=t.netclass, uuid=uuid,
                    node=node)  # fmt: skip

    def candidate(
        self,
        a: Point,
        b: Point,
        width: int,
        layer: str,
        net: str,
        uuid: str | None = None,
    ) -> Track:
        netclass = self.rules.netclass(net)[0] if net else None
        return Track(a, b, width, layer, net, netclass, self.courtyards, uuid)

    # --- the questions

    def blocker(self, t: Track, floor: int = 0, skip=()) -> str | None:
        """What KiCad's DRC would flag the track for, as a reader would name
        it ("R1:2", "track of GND", "the board edge", "rule area X", "pour
        of GND", "hole of J1:1"), or None when it would flag nothing. A
        question a rule kforge cannot settle decides is answered with the
        rule, as blocked. `floor` raises every copper clearance to at least
        it; `skip` is items not to test against (the track itself)."""
        try:
            return self._blocker(t, floor, skip)
        except Unsure as e:
            return str(e)

    def _blocker(self, t: Track, floor: int, skip) -> str | None:
        seg = t.seg
        box = seg.box()
        rules = self.rules
        for item in self.near(box, t.layer):
            if item in skip or not _boxes_meet(box, item.box, self.reach):
                continue
            same = item.connected and item.net == t.net
            if self._physical(t, item, seg):
                return item.name
            if same:
                continue
            flashed = item.flashes is None or t.layer in item.flashes
            if item.kind == "pad" and not flashed:
                others = [] if item.npth else [item.hole]
            elif item.kind == "via" and not flashed:
                others = [item.hole]
            else:
                others = item.shapes
            if others:
                if item.kind == "track" and _crosses(seg, item.shapes[0]):
                    return item.name
                gap = rules.clearance(t, item, t.layer)
                # DRC asks the item with the lower id first
                # (testSingleLayerItemAgainstItem).
                first = None
                if t.uuid and item.uuid:
                    first = t.uuid.lower() < item.uuid.lower()
                if _hits(seg, others, gap, floor, item.name, first=first):
                    return item.name
            if item.hole is not None and (item.kind != "via" or t.layer in item.layers):
                gap = rules.hole_clearance(item, t, t.layer)
                if _hits(seg, [item.hole], gap, 0, item.name + " hole", "hole"):
                    return f"hole of {item.name}"
        for edge in self.edges:
            if not _boxes_meet(box, edge.box, self.reach):
                continue
            gap = rules.edge(edge, t)
            if _hits(seg, edge.shapes, gap, 0, "the board edge", "edge"):
                return "the board edge"
        for layers, area, name, forbids in self.keepouts:
            if (
                "tracks" in forbids
                and t.layer in layers
                and _boxes_meet(box, area.box())
                and collide(seg, area, 0)
            ):
                return name
        for pour in self.pours:
            if pour.net == t.net or t.layer not in pour.layers:
                continue
            if not _boxes_meet(box, pour.box, self.reach):
                continue
            gap = rules.clearance(t, pour, t.layer)
            if _hits(seg, pour.shapes, gap, floor, pour.name):
                return pour.name
        return None

    def _physical(self, t: Track, item: Item, seg: Seg) -> bool:
        """A custom physical_clearance rule's breach, nets aside."""
        if not any(c.kind.startswith("physical") for c in self.rules.custom):
            return False
        gap = self.rules.physical("physical_clearance", t, item, t.layer)
        if gap is not None and _hits(
            seg, item.shapes, gap, 0, item.name, "physical", first=None
        ):
            return True
        if item.hole is not None:
            gap = self.rules.physical("physical_hole_clearance", item, t, t.layer)
            if gap is not None and _hits(
                seg, [item.hole], gap, 0, item.name + " hole", "physical"
            ):
                return True
        return False

    # --- vias

    def via_candidate(
        self,
        at: Point,
        width: int,
        drill: int,
        net: str,
        uuid: str | None = None,
    ) -> Via:
        """A through via with copper on every copper layer, as a new
        PCB_VIA has it (its padstack keeps all layers)."""
        netclass = self.rules.netclass(net)[0] if net else None
        layers = tuple(self.board.order)
        return Via(at, width, drill, net, layers, frozenset(layers), netclass,
                   self.courtyards, uuid)  # fmt: skip

    def via_item(self, v: Via, uuid: str = "", node: Node | None = None) -> Item:
        """The candidate as an item on the board, for replace."""
        circle = Circle(v.at, v.width // 2)
        return Item(
            "via", f"via of {v.net or 'no net'}", frozenset(v.layers), [circle],
            _union_box(circle.box()), net=v.net, netclass=v.netclass,
            hole=v.hole, flashes=v.flashes, uuid=uuid, node=node,
        )  # fmt: skip

    def on_board(self, p: Point) -> bool:
        """Whether p is inside the board's outline (SHAPE_POLY_SET::
        Contains of the outline KiCad builds from Edge.Cuts): a ray to the
        right crosses the outline's lines an odd number of times. A board
        with no outline drawn takes every point as on it."""
        if not self.outline:
            return True
        crossings = 0
        for s in self.outline:
            if isinstance(s, Seg):
                (x1, y1), (x2, y2) = s.a, s.b
                if (y1 > p[1]) != (y2 > p[1]):
                    x = x1 + (p[1] - y1) * (x2 - x1) / (y2 - y1)
                    crossings += x > p[0]
            elif isinstance(s, Arc):
                crossings += _ray_arc(s, p)
        return crossings % 2 == 1

    def smd_pads_near(self, box: Box) -> list[Item]:
        """The SMD pads (pads with no hole) whose box comes near box, in the
        board's order."""
        found: dict[int, Item] = {}
        for layer in ("F.Cu", "B.Cu"):
            for i in self.near(box, layer):
                if i.kind == "pad" and i.hole is None:
                    found.setdefault(id(i), i)
        return sorted(found.values(), key=lambda i: self._seq[id(i)])

    def smd_pad_at_via(
        self, at: Point, width: int, drill: int, own_net: str | None = None
    ) -> Item | None:
        """The first SMD pad, in the board's order, that a via at `at` would
        reach with its ring, or with its hole and MASK_NM round it, or None.
        kforge keeps a via off every SMD pad, own net included, which KiCad's
        DRC does not ask: a via in a pad's mask opening wicks paste, and a
        ring lapping into one leaves the hole under a sliver of mask
        (PCB-VIAPAD). Pads of own_net may be reached: via-in-pad."""
        reach = max(width // 2, drill // 2 + MASK_NM)
        for p in self.smd_pads_near(Circle(at, reach).box()):
            if pad_reaches(p, at, reach) and not (own_net and p.net == own_net):
                return p
        return None

    def via_blocker(self, v: Via, floor: int = 0, skip=()) -> str | None:
        """What KiCad's DRC would flag the via for, named as blocker names
        it, or None when it would flag nothing: copper and hole clearance
        on every layer it spans, hole to hole, the board edge, rule areas
        that forbid vias and kforge's pours; and "outside the board" for a
        via off the board's outline. `floor` and `skip` as for blocker."""
        try:
            return self._via_blocker(v, floor, skip)
        except Unsure as e:
            return str(e)

    def _via_blocker(self, v: Via, floor: int, skip) -> str | None:
        if not self.on_board(v.at):
            return "outside the board"
        rules = self.rules
        box = v.box()
        seen: dict[int, Item] = {}
        # drc_test_provider_copper_clearance.cpp: the via against each item
        # on each layer it spans, as testSingleLayerItemAgainstItem asks.
        for layer in v.layers:
            shape = v.shape(layer)
            for item in self.near(box, layer):
                if item in skip or not _boxes_meet(box, item.box, self.reach):
                    continue
                seen.setdefault(id(item), item)
                if self._via_physical(v, item, layer, shape):
                    return item.name
                if item.connected and item.net == v.net:
                    continue
                flashed = item.flashes is None or layer in item.flashes
                # The item's copper on the layer, or its hole where it has
                # none there; an NPTH with no copper gets no copper test.
                theirs = item.shapes if flashed else [item.hole] if item.hole else []
                tested = (
                    theirs
                    if not (item.kind == "pad" and item.npth and not flashed)
                    else []
                )
                if tested:
                    gap = rules.clearance(v, item, layer)
                    if _hits(shape, tested, gap, floor, item.name):
                        return item.name
                if item.hole is not None and (
                    item.kind != "via" or layer in item.layers
                ):
                    gap = rules.hole_clearance(item, v, layer)
                    if _hits(shape, [item.hole], gap, 0, item.name + " hole", "hole"):
                        return f"hole of {item.name}"
                if theirs:
                    # The via's own hole, which KiCad asks the item of.
                    gap = rules.hole_clearance(v, item, layer)
                    if _hits(v.hole, theirs, gap, 0, item.name, "hole", first=False):
                        return item.name
        # drc_test_provider_hole_to_hole.cpp: drilled holes, whatever their
        # nets. A pad's slot is milled after drilling and not asked.
        for item in seen.values():
            hole = item.hole
            if hole is None or hole.a != hole.b or item.kind not in ("pad", "via"):
                continue
            d = _sub(hole.a, v.at)
            if _sq(d) < DRC_EPSILON * DRC_EPSILON:
                return f"hole of {item.name}"
            actual = max(0, _euclid(d[0], d[1]) - v.drill // 2 - hole.width // 2)
            gap = rules.hole_to_hole(v, item)
            lo, hi = (max(0, g - DRC_EPSILON) for g in (gap.lo, gap.hi))
            if actual < lo:
                return f"hole of {item.name}"
            if actual < hi:
                raise Unsure(
                    f"hole of {item.name} (kforge cannot tell whether rule "
                    f"{gap.why} applies, which decides it)"
                )
        # drc_test_provider_edge_clearance.cpp: a via's padstack is tested on
        # its one layer, F.Cu's ring or hole.
        edge_shape = v.shape(self.board.order[0])
        for edge in self.edges:
            if not _boxes_meet(box, edge.box, self.reach):
                continue
            gap = rules.edge(edge, v)
            if _hits(edge_shape, edge.shapes, gap, 0, "the board edge", "edge"):
                return "the board edge"
        # A rule area that forbids vias: KiCad collides the via's shape on
        # each layer they share with the area's outline shrunk by its
        # epsilon (collidesWithArea); kforge with the outline itself.
        for layers, area, name, forbids in self.keepouts:
            if "vias" not in forbids or not _boxes_meet(box, area.box()):
                continue
            if any(
                collide_circle(v.shape(n), area, 0) for n in v.layers if n in layers
            ):
                return name
        for pour in self.pours:
            if pour.net == v.net:
                continue
            for layer in v.layers:
                if layer not in pour.layers or not _boxes_meet(
                    box, pour.box, self.reach
                ):
                    continue
                gap = rules.clearance(v, pour, layer)
                if _hits(v.shape(layer), pour.shapes, gap, floor, pour.name):
                    return pour.name
        return None

    def _via_physical(self, v: Via, item: Item, layer: str, shape: Circle) -> bool:
        """A custom physical_clearance or physical_hole_clearance rule's
        breach, nets aside."""
        if not any(c.kind.startswith("physical") for c in self.rules.custom):
            return False
        gap = self.rules.physical("physical_clearance", v, item, layer)
        if gap is not None and _hits(shape, item.shapes, gap, 0, item.name, "physical"):
            return True
        holes: list[tuple[Item | Via, Item | Via, Circle | None, Seg]] = []
        if item.hole is not None:
            holes.append((item, v, shape, item.hole))
        holes.append((v, item, None, v.hole))
        for owner, other, probe, hole in holes:
            gap = self.rules.physical("physical_hole_clearance", owner, other, layer)
            if gap is None:
                continue
            if probe is not None and _hits(
                probe, [hole], gap, 0, item.name, "physical"
            ):
                return True
            if probe is None and _hits(
                hole, item.shapes, gap, 0, item.name, "physical", first=None
            ):
                return True
        return False


def _ray_arc(arc: Arc, p: Point) -> int:
    """How many times a ray from p to the right crosses an arc's centre
    line."""
    c, r = arc.centre, arc.radius
    dy = p[1] - c[1]
    if abs(dy) >= r:
        return 0
    dx = math.sqrt(r * r - dy * dy)
    n = 0
    for x in (c[0] - dx, c[0] + dx):
        if x > p[0] and _slice_contains(arc, (round(x), p[1])):
            n += 1
    return n


def _crosses(seg: Seg, other: Shape) -> bool:
    """Two straight tracks that cross: KiCad's tracks_crossing."""
    return isinstance(other, Seg) and _intersects(seg.a, seg.b, other.a, other.b)


def _hits(
    seg: Seg | Circle,
    shapes,
    gap: Gap,
    floor: int,
    name: str,
    test: str = "copper",
    first: bool | None = True,
) -> bool:
    """Whether the track comes nearer any of shapes than gap allows, less
    the DRC's epsilon (but for a physical clearance, which KiCad holds
    whole). `test` is what KiCad does with a clearance of 0:
    "copper" (another net's copper) tests none, not even for a short, so
    kforge keeps the track from touching it; "edge" and "hole" test for
    overlap; "physical" tests nothing. `first`: whether KiCad asks the
    track first, None where kforge cannot tell, which takes the stricter
    answer. Raises Unsure where the answer turns on a rule kforge cannot
    settle."""

    def at(clearance: int) -> bool:
        c = max(clearance, floor)
        if test == "physical":
            # drc_test_provider_physical_clearance.cpp collides at the
            # rule itself, with no epsilon off it.
            if c <= 0:
                return False
        else:
            c -= DRC_EPSILON
        c = max(1, c) if test == "copper" else max(0, c)
        for s in shapes:
            if isinstance(seg, Circle):
                if collide_circle(seg, s, c):
                    return True
                continue
            if first is not False and collide(seg, s, c):
                return True
            if first is not True and collide(seg, s, c, first=False):
                return True
        return False

    if at(gap.lo):
        return True
    if gap.hi == gap.lo or not at(gap.hi):
        return False
    raise Unsure(
        f"{name} (kforge cannot tell whether rule {gap.why} applies, which decides it)"
    )


# --- shapes from the file ------------------------------------------------------------


# A pad's or via's hole drilled from one side to a depth, or a second
# drill (pcb_io_kicad_sexpr_parser.cpp): KiCad takes its copper off the
# layers it reaches (IsBackdrilledOrPostMachined).
_MACHINED = ("backdrill", "tertiary_drill", "front_post_machining",
             "back_post_machining")  # fmt: skip


def _refuse_machined(node: Node, owner: str) -> None:
    for head in _MACHINED:
        if node.first(head) is not None:
            raise ForgeError(
                f"{owner} is back-drilled or post-machined ({head}), which takes "
                "its copper off some layers in a way kforge does not read"
            )


def _uuid(node: Node) -> str:
    u = node.first("uuid") or node.first("tstamp")
    return u.atom() if u is not None and u.atoms() else ""


def _layer_of(node: Node) -> str:
    lay = node.first("layer")
    return lay.atom() if lay is not None and lay.atoms() else ""


def _copper_layer(node: Node) -> str:
    layer = _layer_of(node)
    return layer if layer.endswith(".Cu") else ""


def _local(node: Node) -> int | None:
    """A pad's or footprint's own (clearance ...), as an override."""
    c = node.first("clearance")
    return _nm(c.atom()) if c is not None and c.atoms() else None


def _union_box(*boxes: Box) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))  # fmt: skip


def _points_box(pts) -> Box:
    return (min(p[0] for p in pts), min(p[1] for p in pts),
            max(p[0] for p in pts), max(p[1] for p in pts))  # fmt: skip


def _drawing_points(node: Node, move) -> list[Point]:
    """A courtyard drawing's points, for its box."""
    kind = node.head.split("_", 1)[1]
    if kind == "poly":
        return [move(p) for p in _pts(node, "a courtyard")]
    if kind == "circle":
        c, e = _xy(node, "center"), _xy(node, "end")
        if c is None or e is None:
            return []
        r = _kiround(math.dist(c, e))
        c = move(c)
        return [(c[0] - r, c[1] - r), (c[0] + r, c[1] + r)]
    return [move(p) for h in ("start", "mid", "end") if (p := _xy(node, h)) is not None]


def _rect_or_poly(corners: list[Point]) -> Shape:
    """A pad's four corners: a SHAPE_RECT square on, else a SHAPE_SIMPLE."""
    c = corners
    if (c[0][1] == c[1][1] and c[1][0] == c[2][0] and c[2][1] == c[3][1] and c[3][0] == c[0][0]) or (
        c[0][0] == c[1][0] and c[1][1] == c[2][1] and c[2][0] == c[3][0] and c[3][1] == c[0][1]
    ):  # fmt: skip
        return Rect(min(c[2][0], c[0][0]), min(c[2][1], c[0][1]),
                    abs(c[2][0] - c[0][0]), abs(c[2][1] - c[0][1]))  # fmt: skip
    return Poly(tuple(c))


def _pad_shapes(b: _Board, pad, pos: Point) -> list[Shape]:
    """PAD::buildEffectiveShape: the pad's copper as the shapes KiCad
    collides, on the board."""
    node = _pad_node(pad)
    angle = pad.angle
    at = _moved(pos, _rot(pad.offset, angle)) if pad.offset != (0, 0) else pos
    sx, sy = pad.size
    shape = _pad_shape(node)
    custom = shape == "custom"
    if custom:
        shape = "rect" if pad.anchor == "rect" else "circle"
    out: list[Shape] = []
    if shape == "circle" or (shape == "oval" and sx == sy):
        out.append(Circle(at, sx // 2))
    elif shape == "oval":
        half = min(sx // 2, sy // 2)
        hl = _rot((sx // 2 - half, sy // 2 - half), angle)
        out.append(Seg(_sub(at, hl), _moved(at, hl), half * 2))
    elif shape in ("rect", "trapezoid", "roundrect"):
        r = (
            _kiround(min(sx, sy) * _ratio(node, "roundrect_rratio", 0.25))
            if shape == "roundrect"
            else 0
        )
        hx, hy = sx // 2 - r, sy // 2 - r
        tdx = tdy = 0
        if r and hx < 100 and hy < 100:
            return [Circle(at, r)]
        if not r and shape == "trapezoid":
            tdx, tdy = _cdiv(pad.delta[0], 2), _cdiv(pad.delta[1], 2)
        corners = [(-hx - tdy, hy + tdx), (hx + tdy, hy - tdx),
                   (hx - tdy, -hy + tdx), (-hx + tdy, -hy - tdx)]  # fmt: skip
        corners = [_moved(_rot(p, angle), at) for p in corners]
        out.append(_rect_or_poly(corners))
        if r:
            out += [Seg(p, q, r * 2) for p, q in _edges(corners)]
    elif shape == "chamfered_rect":
        radius = _kiround(min(sx, sy) * _ratio(node, "roundrect_rratio", 0.25))
        ring = _round_chamfered(
            at, pad.size, angle, radius, _ratio(node, "chamfer_ratio", 0.2),
            _chamfer_corners(node), 0, b.max_error, False,
        )  # fmt: skip
        out.append(Poly(tuple(ring)))
    else:
        raise ForgeError(
            f"{pad.owner}: a pad shaped {shape!r}, which kforge cannot read"
        )
    if custom:
        prims = node.first("primitives")
        for prim in prims.items if prims is not None else []:
            if isinstance(prim, Node) and prim.head.startswith("gr_"):
                out += _effective(
                    prim, lambda p: _moved(_rot(p, angle), at), pad.owner, edge=False
                )
    return out


def _effective(node: Node, move, owner: str, edge: bool) -> list[Shape]:
    """EDA_SHAPE::makeEffectiveShapes of a drawing, each point passed
    through `move`. On Edge.Cuts KiCad's edge check takes every line at no
    width, and a rectangle or polygon as its sides."""
    kind = node.head.split("_", 1)[1]
    for end in ("start_shape", "end_shape"):
        ending = node.first(end)
        if ending is not None and ending.atoms() and ending.atom() != "none":
            raise ForgeError(
                f"{owner}: a {node.head} with an arrow or other line ending, "
                "which kforge does not draw; take the ending off"
            )
    width = 0 if edge else _width(node)
    fill = False if edge else _filled(node, kind)
    if not edge and width <= 0 and not fill:
        raise ForgeError(
            f"{owner}: a {node.head} on copper with no line width, which KiCad "
            "draws at a default width kforge does not know; give it a width"
        )
    out: list[Shape] = []
    if kind == "line":
        return [Seg(move(_xy(node, "start")), move(_xy(node, "end")), width)]
    if kind == "arc":
        s, m, e = (move(_xy(node, h)) for h in ("start", "mid", "end"))
        return [_drawn_arc(s, m, e, width)]
    if kind == "circle":
        c, e = move(_xy(node, "center")), move(_xy(node, "end"))
        if fill:
            out.append(Circle(c, _kiround(math.dist(c, e))))
        if width > 0 or not fill:
            out.append(_shape_arc(c, e, 360.0, width))
        return out
    if kind == "rect":
        radius = node.first("radius")
        if radius is not None and radius.atoms() and float(radius.atom()) != 0:
            raise ForgeError(
                f"{owner}: a rectangle with rounded corners, which kforge "
                "cannot draw as KiCad does; draw it as a polygon"
            )
        a, b = _xy(node, "start") or (0, 0), _xy(node, "end") or (0, 0)
        corners = [move(p) for p in (a, (b[0], a[1]), b, (a[0], b[1]))]
        if fill:
            out.append(Poly(tuple(corners)))
        if width > 0 or not fill:
            out += [Seg(p, q, width) for p, q in _edges(corners)]
        return out
    if kind == "poly":
        pts = [move(p) for p in _pts(node, owner)]
        if fill and len(pts) >= 3:
            out.append(Poly(tuple(pts)))
        if width > 0 or not fill:
            out += [Seg(p, q, width) for p, q in _edges(pts)]
        return out
    what = {"curve": "a Bezier curve"}.get(kind, f"a {node.head}")
    raise ForgeError(
        f"{owner}: {what}, which kforge cannot measure as KiCad does; draw it "
        "with straight lines, arcs or a polygon"
    )


def pad_reaches(pad: Item, p: Point, reach: int) -> bool:
    """Whether the pad's copper comes within reach of p."""
    return any(collide_circle(Circle(p, 0), s, reach) for s in pad.shapes)
