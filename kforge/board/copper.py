"""The copper KiCad's connection-width and copper-sliver DRC look at, read
from the board file.

It used to come from pcbnew (the SWIG modes copper and layer_copper). It is
built here as KiCad 10 builds it, so PCB-DRC can say where a neck or a sliver
is on KiCad 11, which has no pcbnew:

  * net_copper: one net's copper on one layer, as
    drc_test_provider_connection_width.cpp gathers it: every zone's fill
    (the board's and the footprints'), tracks, and the vias and pads that
    flash there, each turned into a polygon at ARC_HIGH_DEF with the error
    outside, then merged and fractured into single outlines.
  * layer_copper: all copper on one layer, as
    drc_test_provider_sliver_checker.cpp gathers it: every zone's fill and
    every other item on the layer at ARC_LOW_DEF with the error inside,
    merged. Only the outer outlines, which are all that check reads.

Each item becomes the polygon KiCad's TransformShapeToPolygon gives it:
convert_basic_shapes_to_polygon.cpp ported step for step, with KiCad's
rounding. Clipper2's offset (the round joins KiCad grows a custom pad or a
thick polygon with) is ported too. The merging is Clipper's (pyclipper,
Clipper 1), where KiCad's is Clipper2: the merged outline is the same
region, and a point where two edges cross can land 1 nm from KiCad's.

What kforge cannot build as KiCad does is refused, naming the item: text
and other drawings it does not draw on copper, Bezier curves and arcs drawn
on copper, and a pad or via whose copper on a layer depends on what
connects to it there.
"""

from __future__ import annotations

import math
from pathlib import Path

import pyclipper

from kforge import ForgeError
from kforge.board.layout import (
    _footprint,
    _kiround,
    _nm,
    _Pad,
    _padstack_mode,
    _pts,
    _segments_for,
)
from kforge.model.from_pcb import _check_version, _net, _net_names, load_project_rules
from kforge.sexpr import Node, parse_file

Point = tuple[int, int]
Ring = list[Point]
Polygon = list[Ring]  # an outline, then its holes, as SHAPE_POLY_SET keeps one

ARC_HIGH_DEF = 5000  # nm: the error the connection-width check converts at
ARC_LOW_DEF = 20000  # nm: the error the sliver check converts at
DRC_EPSILON = 500  # nm: ADVANCED_CFG m_DRCEpsilon, 0.0005 mm
PAD_MIN_SEGS = 16  # a round pad's fewest sides (PAD::TransformShapeToPolygon)

# RECT_CHAMFER_POSITIONS, as a chamfered pad names its corners.
_CHAMFERS = {"top_left": 1, "top_right": 2, "bottom_left": 4, "bottom_right": 8}


# --- KiCad's arithmetic --------------------------------------------------------


def _cdiv(a: int, b: int) -> int:
    """a / b on integers as C++ divides them: toward zero."""
    q = abs(a) // abs(b)
    return q if (a < 0) == (b < 0) else -q


def _rescale(num: int, value: int, den: int) -> int:
    """KiCad's rescale: num * value / den, rounded half away from zero."""
    product = num * value
    if (product < 0) != (den < 0):
        return _cdiv(product - _cdiv(den, 2), den)
    return _cdiv(product + _cdiv(den, 2), den)


def _normalize(deg: float) -> float:
    """EDA_ANGLE::Normalize: into [0, 360)."""
    while deg < -0.0:
        deg += 360.0
    while deg >= 360.0:
        deg -= 360.0
    return deg


def _sin_cos(deg: float) -> tuple[float, float]:
    """EDA_ANGLE::Sin and Cos, exact at every eighth of a turn."""
    a = _normalize(deg)
    exact = {
        0.0: (0.0, 1.0),
        45.0: (math.sqrt(0.5), math.sqrt(0.5)),
        90.0: (1.0, 0.0),
        135.0: (math.sqrt(0.5), -math.sqrt(0.5)),
        180.0: (0.0, -1.0),
        225.0: (-math.sqrt(0.5), -math.sqrt(0.5)),
        270.0: (-1.0, 0.0),
        315.0: (-math.sqrt(0.5), math.sqrt(0.5)),
    }
    if a in exact:
        return exact[a]
    r = a * (math.pi / 180.0)
    return math.sin(r), math.cos(r)


def _rot(p: Point, deg: float) -> Point:
    """KiCad's RotatePoint about the origin."""
    x, y = p
    a = _normalize(deg)
    if a == 0.0:
        return x, y
    if a == 90.0:
        return y, -x
    if a == 180.0:
        return -x, -y
    if a == 270.0:
        return -y, x
    s, c = _sin_cos(a)
    return _kiround(y * s + x * c), _kiround(y * c - x * s)


def _rot_about(p: Point, centre: Point, deg: float) -> Point:
    x, y = _rot((p[0] - centre[0], p[1] - centre[1]), deg)
    return x + centre[0], y + centre[1]


def _vector_angle(x: float, y: float) -> float:
    """EDA_ANGLE( VECTOR2D ), in degrees."""
    if x == 0 and y == 0:
        return 0.0
    if y == 0:
        return 0.0 if x >= 0 else -180.0
    if x == 0:
        return 90.0 if y >= 0 else -90.0
    if x == y:
        return 45.0 if x >= 0 else -180.0 + 45.0
    if x == -y:
        return -45.0 if x >= 0 else 180.0 - 45.0
    return math.atan2(y, x) / (math.pi / 180.0)


def _norm(x: int, y: int) -> int:
    """VECTOR2I::EuclideanNorm."""
    if abs(x) == abs(y):
        return _kiround(abs(x) * math.sqrt(2))
    if x == 0:
        return abs(y)
    if y == 0:
        return abs(x)
    return _kiround(math.hypot(x, y))


def _resize(v: Point, length: int) -> Point:
    """VECTOR2I::Resize."""
    x, y = v
    if x == 0 and y == 0:
        return 0, 0
    if abs(x) == abs(y):
        nx = ny = abs(length) * math.sqrt(0.5)
    else:
        l_sq = x * x + y * y
        n_sq = length * length
        nx = math.sqrt(_rescale(n_sq, x * x, l_sq))
        ny = math.sqrt(_rescale(n_sq, y * y, l_sq))
    rx = -_kiround(nx) if x < 0 else _kiround(nx)
    ry = -_kiround(ny) if y < 0 else _kiround(ny)
    sign = (length > 0) - (length < 0)
    return rx * sign, ry * sign


def _chord_error(radius: int, segments: int) -> int:
    """CircleToEndSegmentDeltaRadius."""
    segments = max(segments, 3)
    return _kiround(abs(radius * (1 - 1 / math.cos(math.pi / segments))))


def _reflect(a: Point, b: Point, p: Point) -> Point:
    """SEG( a, b ).ReflectPoint( p )."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    l_sq = dx * dx + dy * dy
    if not l_sq:
        cx, cy = p
    else:
        t = dx * (p[0] - a[0]) + dy * (p[1] - a[1])
        cx = a[0] + _rescale(t, dx, l_sq)
        cy = a[1] + _rescale(t, dy, l_sq)
    return 2 * cx - p[0], 2 * cy - p[1]


def _cross(a: Point, b: Point) -> int:
    return a[0] * b[1] - a[1] * b[0]


def _line_intersection(a: Point, b: Point, c: Point, d: Point) -> Point | None:
    """SEG( a, b ).IntersectLines( SEG( c, d ) )."""
    dir1 = (b[0] - a[0], b[1] - a[1])
    dir2 = (d[0] - c[0], d[1] - c[1])
    offset = (c[0] - a[0], c[1] - a[1])
    det = _cross(dir2, dir1)
    if det == 0:
        if _cross(dir1, offset) != 0:
            return None
        if c == d:
            return c
        if a == b:
            return a
        return _cdiv(a[0] + c[0], 2), _cdiv(a[1] + c[1], 2)
    q = _cross(dir1, offset)
    return c[0] + _rescale(q, dir2[0], det), c[1] + _rescale(q, dir2[1], det)


def _side(a: Point, b: Point, p: Point) -> int:
    det = _cross((b[0] - a[0], b[1] - a[1]), (p[0] - a[0], p[1] - a[1]))
    return (det > 0) - (det < 0)


# --- shapes to polygons (convert_basic_shapes_to_polygon.cpp) ------------------


def _circle(c: Point, r: int, error: int, outside: bool, min_segs: int = 0) -> Ring:
    """TransformCircleToPolygon."""
    n = max(min_segs, _segments_for(r, error, 360.0))
    n = (n + 7) // 8 * 8
    delta = 360.0 / n
    if outside:
        r += _chord_error(r, n)
    out = []
    a = delta / 2
    while a < 360.0:
        x, y = _rot((r, 0), a)
        out.append((x + c[0], y + c[1]))
        a += delta
    return out


def _top_x(bot: Point, top: Point, y: int) -> int:
    """Where an edge crosses height y, as Clipper2's TopX finds it."""
    if y == top[1] or top[0] == bot[0]:
        return top[0]
    if y == bot[1]:
        return bot[0]
    dx = (top[0] - bot[0]) / (top[1] - bot[1])
    return bot[0] + round(dx * (y - bot[1]))


def _clip_band(ring: Ring, half: int) -> Ring:
    """A convex ring cut to -half <= y <= half, the cut points where
    Clipper2 puts them."""
    for limit, keep in ((half, lambda y: y <= half), (-half, lambda y: y >= -half)):
        out: Ring = []
        n = len(ring)
        for i in range(n):
            p, q = ring[i], ring[(i + 1) % n]
            if keep(p[1]):
                out.append(p)
            if keep(p[1]) != keep(q[1]) and p[1] != limit and q[1] != limit:
                bot, top = (p, q) if p[1] > q[1] else (q, p)
                out.append((_top_x(bot, top, limit), limit))
        ring = out
    return ring


def _oval(
    a: Point, b: Point, width: int, error: int, outside: bool, min_segs=0
) -> Ring:
    """TransformOvalToPolygon: a track or a stroke from a to b."""
    radius = width // 2
    n = max(min_segs, _segments_for(radius, error, 360.0))
    n = (n + 7) // 8 * 8
    delta = 360.0 / n
    if outside:
        radius += _chord_error(radius, n)
    end = (b[0] - a[0], b[1] - a[1])
    start = a
    if end[0] < 0:
        end = (a[0] - b[0], a[1] - b[1])
        start = b
    angle = _vector_angle(end[0], end[1])
    length = _norm(*end)
    ring: Ring = [(length, radius)]
    t = delta / 2
    while t < 180.0:
        x, y = _rot((0, radius), t)
        ring.append((x + length, y))
        t += delta
    ring += [(length, -radius), (0, -radius)]
    t = delta / 2
    while t < 180.0:
        ring.append(_rot((0, -radius), t))
        t += delta
    ring.append((0, radius))
    ring = _clip_band(ring, width // 2)
    return [_moved(_rot(p, -angle), start) for p in ring]


def _moved(p: Point, by: Point) -> Point:
    return p[0] + by[0], p[1] + by[1]


def _corners(corners: list[list], inflate: int, error: int, outside: bool) -> Ring:
    """CornerListToPolygon: corners as [position, radius], clockwise."""
    out: Ring = []
    incoming = _sub(corners[0][0], corners[-1][0])
    count = len(corners)
    for i in range(count):
        pos, radius = corners[i]
        nxt = corners[(i + 1) % count][0]
        outgoing = _sub(nxt, pos)
        if not (inflate or radius):
            out.append(pos)
            incoming = outgoing
            continue
        corner = pos
        if (incoming[0] == 0 and outgoing[1] == 0) or (
            incoming[1] == 0 and outgoing[0] == 0
        ):
            end_angle = 90.0
            tan_half = 1.0
        else:
            cos_num = (
                float(incoming[0]) * outgoing[0] + float(incoming[1]) * outgoing[1]
            )
            cos_den = float(_norm(*incoming)) * _norm(*outgoing)
            angle = math.acos(cos_num / cos_den)
            tan_half = math.tan((math.pi - angle) / 2)
            end_angle = angle / (math.pi / 180.0)
        perp = (-incoming[1], incoming[0])
        if inflate and tan_half:
            radius += inflate
            corner = _moved(
                _moved(corner, _resize(incoming, int(inflate / tan_half))),
                _resize(perp, -inflate),
            )
        segs = max(16, _segments_for(radius, error, 360.0))
        step = 360.0 / segs
        last = end_angle
        if last > 0:
            while last > step:
                last -= step
        else:
            while last < -step:
                last += step
        at = step if last == 0 else (step + last) / 2
        transition = radius / tan_half if tan_half > 0 else 0
        arc_start = _sub(corner, _resize(incoming, int(transition)))
        centre = _moved(arc_start, _resize(perp, radius))
        if not outside:
            arc_end = _reflect(corner, centre, arc_start)
            origin = _sub(arc_start, centre)
            out.append(arc_start)
        else:
            extend = _chord_error(radius, segs)
            arc_start = _moved(arc_start, _resize(perp, -extend))
            origin = _sub(arc_start, centre)
            seg_a = _sub(corner, incoming)
            prev = arc_start
            arc_end = corner
            while at < end_angle:
                pt = _moved(_rot(origin, -at), centre)
                at += step
                if _side(seg_a, corner, pt) > 0:
                    cross = _line_intersection(seg_a, corner, prev, pt)
                    if cross is None:
                        raise ForgeError("a rounded corner KiCad could not draw")
                    out += [cross, pt]
                    arc_end = _reflect(corner, centre, cross)
                    break
                end_angle -= step
                prev = pt
        while at < end_angle:
            out.append(_moved(_rot(origin, -at), centre))
            at += step
        out.append(arc_end)
        incoming = outgoing
    return out


def _sub(a: Point, b: Point) -> Point:
    return a[0] - b[0], a[1] - b[1]


def _drop_repeats(corners: list[list]) -> None:
    """CornerListRemoveDuplicates."""
    prev = corners[0][0]
    for i in range(len(corners) - 1, -1, -1):
        if corners[i][0] == prev:
            del corners[i]
        else:
            prev = corners[i][0]


def _place(ring: Ring, angle: float, at: Point) -> Ring:
    return [_moved(_rot(p, angle) if angle else p, at) for p in ring]


def _trapezoid(at, size, angle, ddx, ddy, error, outside) -> Ring:
    """TransformTrapezoidToPolygon, no inflation."""
    sx, sy = _cdiv(size[0], 2), _cdiv(size[1], 2)
    corners = [
        [(-sx + ddy, -sy - ddx), 0],
        [(sx - ddy, -sy + ddx), 0],
        [(sx + ddy, sy - ddx), 0],
        [(-sx - ddy, sy + ddx), 0],
    ]
    if abs(ddy) == abs(sx) or abs(ddx) == abs(sy):
        _drop_repeats(corners)
    return _place(_corners(corners, 0, error, outside), angle, at)


def _round_chamfered(
    at, size, angle, radius, ratio, chamfers, inflate, error, outside
) -> Ring:
    """TransformRoundChamferedRectToPolygon, inflate >= 0."""
    sx, sy = _cdiv(size[0], 2), _cdiv(size[1], 2)
    corners = [
        [(-sx, -sy), radius],
        [(sx, -sy), radius],
        [(sx, sy), radius],
        [(-sx, sy), radius],
    ]
    if chamfers:
        shorter = min(size)
        chamfer = max(0, _kiround(ratio * shorter))
        ids = (1, 2, 8, 4)  # top left, top right, bottom right, bottom left
        sign = (0, 1, -1, 0, 0, -1, 1, 0)
        pos = 0
        for cc in range(4):
            if chamfers & ids[cc]:
                corners[pos][1] = 0
                if chamfer:
                    corners.insert(pos + 1, list(corners[pos]))
                    (x, y), _ = corners[pos]
                    corners[pos][0] = (
                        x + sign[(2 * cc) & 7] * chamfer,
                        y + sign[(2 * cc - 2) & 7] * chamfer,
                    )
                    (x, y), _ = corners[pos + 1]
                    corners[pos + 1][0] = (
                        x + sign[(2 * cc + 1) & 7] * chamfer,
                        y + sign[(2 * cc - 1) & 7] * chamfer,
                    )
                    pos += 1
            pos += 1
        if chamfers.bit_count() > 1 and 2 * chamfer >= shorter:
            _drop_repeats(corners)
    return _place(_corners(corners, inflate, error, outside), angle, at)


def _seg_distance(a: Point, b: Point, p: Point) -> int:
    """SEG( a, b ).Distance( p )."""
    ab = (b[0] - a[0], b[1] - a[1])
    ap = (p[0] - a[0], p[1] - a[1])
    e = ap[0] * ab[0] + ap[1] * ab[1]
    if e <= 0:
        sq = ap[0] ** 2 + ap[1] ** 2
    else:
        f = ab[0] ** 2 + ab[1] ** 2
        if e >= f:
            sq = (p[0] - b[0]) ** 2 + (p[1] - b[1]) ** 2
        else:
            g = (ap[0] ** 2 + ap[1] ** 2) - (float(e) * e) / f
            sq = 0 if g < 0 else _kiround(g)
    return math.isqrt(sq)


class _Chord:
    """ARC_CHORD_PARAMS: an arc by its chord, sagitta and the side it bows."""

    def __init__(self, s: Point, m: Point, e: Point):
        self.valid = False
        dx, dy = float(e[0]) - s[0], float(e[1]) - s[1]
        self.chord = math.sqrt(dx * dx + dy * dy)
        if self.chord <= 0.0:
            return
        mx, my = float(m[0]) - s[0], float(m[1]) - s[1]
        cross = mx * dy - my * dx
        if cross == 0.0:
            return
        self.sagitta = abs(cross) / self.chord
        if self.sagitta <= 0.0:
            return
        self.half = self.chord / 2.0
        self.radius = (self.half * self.half + self.sagitta * self.sagitta) / (
            2.0 * self.sagitta
        )
        if self.radius <= 0.0:
            return
        self.ux, self.uy = dx / self.chord, dy / self.chord
        self.nx, self.ny = -self.uy, self.ux
        if cross < 0.0:
            self.nx, self.ny = -self.nx, -self.ny
        self.offset = self.radius - self.sagitta
        self.midx = (float(s[0]) + e[0]) * 0.5
        self.midy = (float(s[1]) + e[1]) * 0.5
        self.valid = True

    def angle(self) -> float:
        base = 2.0 * math.asin(min(1.0, max(0.0, self.half / self.radius)))
        return 2.0 * math.pi - base if self.sagitta > self.radius else base

    def _end_angle(self, sign: float) -> float:
        sin_half = self.half / self.radius
        cos_half = self.offset / self.radius
        return _vector_angle(
            sign * sin_half * self.ux - cos_half * self.nx,
            sign * sin_half * self.uy - cos_half * self.ny,
        )

    def start_angle(self) -> float:
        return self._end_angle(-1.0)

    def end_angle(self) -> float:
        return self._end_angle(1.0)

    def point(self, alpha: float, radius: float) -> Point:
        u = radius * math.sin(alpha)
        n = self.offset - radius * math.cos(alpha)
        return (
            _kiround(self.midx + self.ux * u + self.nx * n),
            _kiround(self.midy + self.uy * u + self.ny * n),
        )


def _arc_through(s: Point, m: Point, e: Point, accuracy: int, outside: bool, offset):
    """ConvertArcToPolyline by three points, `offset` off the arc's radius."""
    c = _Chord(s, m, e)
    if not c.valid:
        return [s] if e == s else [s, e]
    sweep = c.angle()
    if sweep <= 0.0:
        return [s, e]
    radius = c.radius + offset
    sweep_deg = sweep / (math.pi / 180.0)
    n = 2
    r_seg = _kiround(min(abs(radius), float(2**31 - 1)))
    if r_seg >= accuracy:
        n = _segments_for(r_seg, accuracy, sweep_deg) + 1
    half = sweep / 2.0
    delta = sweep / n
    if not outside:
        return [c.point(-half + delta * i, radius) for i in range(n + 1)]
    seg360 = abs(_kiround(n * 360.0 / sweep_deg))
    if seg360 <= 0:
        return [c.point(-half + delta * i, radius) for i in range(n + 1)]
    wide = radius + float(_chord_error(r_seg, seg360))
    out = [c.point(-half, radius)]
    out += [c.point(-half + delta * (i + 0.5), wide) for i in range(n)]
    out.append(c.point(half, radius))
    return out


def _arc_about(c: Point, r: int, start: float, sweep: float, accuracy: int, outside):
    """ConvertArcToPolyline by centre, radius and angles (degrees)."""
    n = 2
    if r >= accuracy:
        n = _segments_for(r, accuracy, sweep) + 1
    delta = sweep / n

    def at(radius, deg):
        s, co = _sin_cos(deg)
        return _kiround(c[0] + radius * co), _kiround(c[1] + radius * s)

    if not outside:
        out, rot = [], start
        for _ in range(n + 1):
            out.append(at(r, rot))
            rot += delta
        return out
    seg360 = abs(_kiround(n * 360.0 / sweep))
    wide = r + _chord_error(r, seg360)
    out = [at(r, start)]
    rot = start + delta / 2
    for _ in range(n):
        out.append(at(wide, rot))
        rot += delta
    out.append(at(r, start + sweep))
    return out


def _arc_track(s: Point, m: Point, e: Point, width: int, error: int, outside: bool):
    """TransformArcToPolygon: an arc track, or a stroke drawn as an arc."""
    bow = _seg_distance(s, e, m)
    if bow <= 1:
        return _oval(s, e, width + bow, error, outside)
    p0, p1 = s, e
    if (m[0] - s[0]) * (e[1] - s[1]) - (m[1] - s[1]) * (e[0] - s[0]) < 0:
        p0, p1 = e, s
    c = _Chord(p0, m, p1)
    if not c.valid:
        return _oval(s, e, width, error, outside)
    start, end = c.start_angle(), c.end_angle()
    half = width // 2
    out = _arc_about(p0, half, start - 180.0, 180.0, error, outside)
    out += _arc_through(p0, m, p1, error, outside, half)
    out += _arc_about(p1, half, end, 180.0, error, outside)
    if c.radius - half > 0:
        out += _arc_through(p1, m, p0, error, not outside, -half)
    return out


# --- Clipper2's offset, round joins on closed polygons -------------------------


def _offset(rings: list[Ring], delta: float, error: int) -> list[Polygon]:
    """SHAPE_POLY_SET::Inflate( delta, ROUND_ALL_CORNERS, error ) of one
    polygon (its outline and holes): ClipperOffset's points, then its union."""
    # Outline positive, holes negative (convertToClipper2), then no repeats.
    rings = [
        _strip(r if (pyclipper.Area(r) >= 0) == (i == 0) else r[::-1])
        for i, r in enumerate(rings)
    ]
    rings = [r for r in rings if r]
    if not rings:
        return []
    segs = max(6, _segments_for(abs(int(delta)), error, 360.0))
    arc_tol = abs(delta) * (1.0 - math.cos(math.pi / segs))
    boxes = [_box(r) for r in rings]
    lowest, low = -1, None
    for i, (x0, _, _, y1) in enumerate(boxes):
        if low is None or y1 > low[1] or (y1 == low[1] and x0 < low[0]):
            low, lowest = (x0, y1), i
    holes = [pyclipper.Area(r) < 0 for r in rings]
    reversed_ = lowest >= 0 and holes[lowest]
    group_delta = -delta if reversed_ else delta
    if abs(delta) < 0.5:
        out = rings
    else:
        abs_delta = abs(group_delta)
        tol = (
            min(abs_delta, arc_tol)
            if arc_tol > 1e-12
            else math.log10(2 + abs_delta) * 0.25
        )
        steps_360 = min(math.pi / math.acos(1 - tol / abs_delta), abs_delta * math.pi)
        step_sin = math.sin(2 * math.pi / steps_360)
        step_cos = math.cos(2 * math.pi / steps_360)
        if group_delta < 0:
            step_sin = -step_sin
        steps_rad = steps_360 / (2 * math.pi)
        out = []
        for ring, (x0, y0, x1, y1), hole in zip(rings, boxes, holes, strict=True):
            if len(ring) == 1:
                raise ForgeError("a polygon of one point, which kforge cannot grow")
            if (group_delta > 0) == (hole != reversed_) and min(x1 - x0, y1 - y0) <= (
                -group_delta * 2
            ):
                continue
            out.append(_offset_ring(ring, group_delta, step_sin, step_cos, steps_rad))
    c = pyclipper.Pyclipper()
    c.AddPaths(out, pyclipper.PT_SUBJECT, True)
    fill = pyclipper.PFT_NEGATIVE if reversed_ else pyclipper.PFT_POSITIVE
    rings = [[tuple(p) for p in r] for r in c.Execute(pyclipper.CT_UNION, fill, fill)]
    return _nest([r[::-1] for r in rings] if reversed_ else rings)


def _strip(ring: Ring) -> Ring:
    out: Ring = []
    for p in ring:
        if not out or out[-1] != p:
            out.append(p)
    while len(out) > 1 and out[-1] == out[0]:
        out.pop()
    return out


def _box(ring: Ring):
    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    return min(xs), min(ys), max(xs), max(ys)


def _offset_ring(ring: Ring, delta: float, step_sin, step_cos, steps_rad) -> Ring:
    n = len(ring)
    norms = []
    for i in range(n):
        a, b = ring[i], ring[(i + 1) % n]
        if a == b:
            norms.append((0.0, 0.0))
            continue
        dx, dy = float(b[0] - a[0]), float(b[1] - a[1])
        inv = 1.0 / math.hypot(dx, dy)
        norms.append((dy * inv, -dx * inv))
    out: Ring = []

    def perp(p, nm):
        return (
            round_half_away(p[0] + nm[0] * delta),
            round_half_away(p[1] + nm[1] * delta),
        )

    k = n - 1
    for j in range(n):
        pj = ring[j]
        if pj == ring[k]:
            k = j
            continue
        nj, nk = norms[j], norms[k]
        sin_a = nj[1] * nk[0] - nk[1] * nj[0]
        cos_a = nj[0] * nk[0] + nj[1] * nk[1]
        sin_a = max(-1.0, min(1.0, sin_a))
        if abs(delta) <= 1e-12:
            out.append(pj)
        elif cos_a > -0.99 and sin_a * delta < 0:
            out += [perp(pj, nk), pj, perp(pj, nj)]
        else:
            angle = math.atan2(sin_a, cos_a)
            vx, vy = nk[0] * delta, nk[1] * delta
            out.append((round_half_away(pj[0] + vx), round_half_away(pj[1] + vy)))
            steps = math.ceil(steps_rad * abs(angle))
            for _ in range(1, steps):
                vx, vy = vx * step_cos - step_sin * vy, vx * step_sin + vy * step_cos
                out.append((round_half_away(pj[0] + vx), round_half_away(pj[1] + vy)))
            out.append(perp(pj, nj))
        k = j
    return out


def round_half_away(v: float) -> int:
    """std::round."""
    return int(math.copysign(math.floor(abs(v) + 0.5), v))


# --- polygon sets ----------------------------------------------------------------


def _union(polys: list[Polygon]) -> list[Polygon]:
    """SHAPE_POLY_SET::Simplify: every outline and hole merged, NonZero, then
    listed as importTree lists Clipper's tree: each outline with its holes,
    an island inside a hole listed before its owner.

    Not the same on every machine: pyclipper's Clipper 1 sorts local minima
    by height with std::sort, which orders minima at one height differently
    in libc++ (macOS) and libstdc++ (Linux), and that can change which
    points in line with their neighbours survive, and so where a hole's
    fracture bridge lands. Clipper2 sorts them with std::stable_sort. Up to
    pyclipper 1.4.0 a neck's or a sliver's location can differ by machine
    at a fracture bridge; connection_width.new_necks does not depend on it."""
    paths = []
    for poly in polys:
        for i, ring in enumerate(poly):
            ring = _strip(ring)
            if len(ring) < 3:
                continue
            if (pyclipper.Area(ring) >= 0) != (i == 0):
                ring = ring[::-1]
            paths.append(ring)
    if not paths:
        return []
    c = pyclipper.Pyclipper()
    # Clipper2 keeps a point in line with its neighbours, and never leaves an
    # outline touching itself; Clipper does neither unless told.
    c.PreserveCollinear = True
    c.StrictlySimple = True
    c.AddPaths(paths, pyclipper.PT_SUBJECT, True)
    # Clipper's own tree (Execute2) takes seconds on a fill with hundreds of
    # holes, so the rings are put in their places here. Clipper can leave a
    # two-point ring where it split an outline; Clipper2 drops those.
    rings = [[tuple(p) for p in r] for r in c.Execute(
        pyclipper.CT_UNION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO
    ) if len(r) > 2]  # fmt: skip
    return _nest(rings)


def _nest(rings: list[Ring]) -> list[Polygon]:
    """Clipper's rings as a tree: each hole in the smallest outline around
    it, each outline in the smallest hole around it, if any."""
    area = [pyclipper.Area(r) for r in rings]
    boxes = [_box(r) for r in rings]

    def inside(i: int, j: int) -> bool:
        """Ring i lies inside ring j (they never cross; they may touch)."""
        a, b = boxes[i], boxes[j]
        if a[0] < b[0] or a[1] < b[1] or a[2] > b[2] or a[3] > b[3]:
            return False
        for p in rings[i]:
            where = pyclipper.PointInPolygon(p, rings[j])
            if where != -1:  # -1: on j's edge, which says nothing
                return where == 1
        return abs(area[i]) < abs(area[j])

    def parent(i: int, hole: bool) -> int | None:
        around = [
            j for j in range(len(rings))
            if (area[j] < 0) != hole and abs(area[j]) > abs(area[i]) and inside(i, j)
        ]  # fmt: skip
        return min(around, key=lambda j: abs(area[j]), default=None)

    holes: dict[int | None, list[int]] = {}
    islands: dict[int | None, list[int]] = {}
    for i in range(len(rings)):
        if area[i] < 0:
            holes.setdefault(parent(i, True), []).append(i)
        else:
            islands.setdefault(parent(i, False), []).append(i)
    out: list[Polygon] = []

    def take(i: int) -> None:
        poly = [rings[i]]
        for h in holes.get(i, []):
            poly.append(rings[h])
            for island in islands.get(h, []):
                take(island)
        out.append(poly)

    for i in islands.get(None, []):
        take(i)
    return out


def _fracture(poly: Polygon) -> Ring:
    """fractureSingleCacheFriendly: an outline and its holes as one ring,
    each hole bridged to the edge on its left at its leftmost point."""
    if len(poly) == 1:
        return poly[0]
    info = []
    for index, ring in enumerate(poly):
        left, x_min, y_min = -1, None, None
        for i, (x, y) in enumerate(ring):
            if x_min is None or x < x_min:
                x_min, left = x, i
            if y_min is None or y < y_min:
                y_min = y
        info.append([index, left, x_min, y_min])
    info[1:] = sorted(info[1:], key=lambda r: (r[2], r[3]))
    # Each edge: [p1, p2, next]
    edges: list = []
    first = True
    for row in info:
        ring = poly[row[0]]
        provoking = len(edges)
        for i in range(len(ring) - 1):
            edges.append([ring[i], ring[i + 1], len(edges) + 1])
        edges.append([ring[-1], ring[0], provoking])
        if not first:
            row[0] = provoking
            row[3] = len(edges)
            edges += [None, None, None]
        first = False
    for provoking, left, _, bridge in info[1:]:
        if not _bridge(edges, provoking, provoking + left, bridge):
            raise ForgeError("a polygon KiCad could not fracture")
    out: Ring = []
    e = edges[0]
    while e[2] != 0:
        out.append(e[0])
        e = edges[e[2]]
    out.append(e[0])
    return out


def _bridge(edges: list, provoking: int, index: int, bridge: int) -> bool:
    """processHole: join the hole whose leftmost edge is `index` to the
    nearest edge on its left."""
    x, y = edges[index][0]
    best, best_x, nearest = None, 0, None
    for i in range(provoking):
        e = edges[i]
        (x1, y1), (x2, y2) = e[0], e[1]
        if not ((y >= y1 or y >= y2) and (y <= y1 or y <= y2)):
            continue
        if y1 == y2:
            xi = max(x1, x2)
        else:
            xi = x1 + _rescale(x2 - x1, y - y1, y2 - y1)
        d = x - xi
        if d >= 0 and (best is None or d < best):
            best, best_x, nearest = d, xi, i
    if nearest is None:
        return False
    split = (best_x, y)
    e = edges[nearest]
    edges[bridge] = [split, edges[index][0], index]
    edges[bridge + 1] = [edges[index][0], split, bridge + 2]
    edges[bridge + 2] = [split, e[1], e[2]]
    e[1], e[2] = split, bridge
    last = index
    while edges[last][2] != index:
        last = edges[last][2]
    edges[last][2] = bridge + 1
    return True


def _fractured(polys: list[Polygon]) -> list[Ring]:
    """SHAPE_POLY_SET::Fracture: merged, then each outline and its holes as
    one ring."""
    return [_fracture(p) for p in _union(polys)]


# --- the board -------------------------------------------------------------------


def _xy(node: Node, head: str) -> Point | None:
    c = node.first(head)
    if c is None or len(c.atoms()) < 2:
        return None
    return _nm(c.atom(0)), _nm(c.atom(1))


def _copper_layers(root: Node) -> tuple[list[str], dict[str, str]]:
    """The board's copper layers from top to bottom, and each by the names
    KiCad's reports use: a layer's own name ("In1.Cu") and the name the
    board gives it ("GND")."""
    names = []
    aliases = {}
    layers = root.first("layers")
    for item in layers.items if layers is not None else []:
        if isinstance(item, Node) and item.atoms():
            name = item.atom(0)
            if name.endswith(".Cu"):
                names.append(name)
                aliases[name] = name
                if len(item.atoms()) > 2:
                    aliases.setdefault(item.atom(2), name)
    inner = sorted(
        (n for n in names if n.startswith("In")), key=lambda n: int(n[2:-3] or 0)
    )
    order = [n for n in ("F.Cu",) if n in names] + inner
    return order + [n for n in ("B.Cu",) if n in names], aliases


def _on(layers, layer: str, order: list[str]) -> bool:
    """Is a pad or zone whose (layers ...) are `layers` on copper `layer`?"""
    for lay in layers:
        if lay == layer or lay == "*.Cu":
            return True
        if lay == "F&B.Cu" and layer in ("F.Cu", "B.Cu"):
            return True
    return False


def _unconnected_mode(node: Node) -> tuple[str, set[str]]:
    """How a pad or via treats copper layers nothing connects to on
    (UNCONNECTED_LAYER_MODE, as the file sets it), and the layers
    (zone_layer_connections ...) forces it to flash on."""
    mode = "keep_all"
    forced: set[str] = set()
    for item in node.items:
        if not isinstance(item, Node):
            continue
        on = not item.atoms() or item.atom() == "yes"
        if item.head == "remove_unused_layers":
            if node.head == "pad":
                mode = "remove_all" if on else "keep_all"
            elif on:
                mode = "remove_all"
        elif item.head == "keep_end_layers":
            if node.head == "pad":
                mode = "remove_except_ends" if on else "remove_all"
            elif on:
                mode = "remove_except_ends"
        elif item.head == "start_end_only" and on:
            mode = "start_end_only"
        elif item.head == "zone_layer_connections":
            forced = set(item.atoms())
    return mode, forced


class _Board:
    """What the two checks read from one board file."""

    def __init__(self, pcb: Path):
        self.pcb = Path(pcb)
        root = parse_file(self.pcb)
        _check_version(root, self.pcb)
        self.root = root
        pro = self.pcb.with_suffix(".kicad_pro")
        rules = load_project_rules(pro)[0] if pro.exists() else {}
        # BOARD_DESIGN_SETTINGS clamps it to 0.0001 .. 1 mm.
        self.max_error = min(1_000_000, max(100, _nm(rules.get("max_error", 0.005))))
        self.names = _net_names(root)
        self.order, self.aliases = _copper_layers(root)
        self.footprints = [
            f
            for n in root.all("footprint")
            if (f := _footprint(n, self.names, self.pcb)) is not None
        ]

    def zones(self):
        """Every zone with copper: the board's and the footprints', owner
        named for a refusal."""
        for z in self.root.all("zone"):
            yield z, f"{self.pcb}: a zone"
        for fp in self.footprints:
            for z in fp.node.all("zone"):
                yield z, f"{fp.owner}: its zone"

    def fill(self, zone: Node, layer: str, owner: str) -> list[Polygon]:
        """A zone's fill on a layer, as saved: one outline for each
        (filled_polygon ...), already fractured by KiCad."""
        if zone.first("keepout") is not None:
            return []
        out = []
        for fp in zone.all("filled_polygon"):
            lay = fp.first("layer")
            if lay is not None and lay.atoms() and lay.atom() == layer:
                ring = _pts(fp, owner)
                if ring:
                    out.append([ring])
        return out

    def layer(self, name: str) -> str:
        """A copper layer by either of its names, as the file names it."""
        if name not in self.aliases:
            raise ForgeError(f"{self.pcb} has no copper layer {name}")
        return self.aliases[name]

    def tracks(self) -> list[Node]:
        """The segments, arcs and vias, in the file's order."""
        return [
            n for n in self.root.items
            if isinstance(n, Node) and n.head in ("segment", "arc", "via")
        ]  # fmt: skip

    def net(self, node: Node) -> str:
        return _net(node.first("net"), self.names) or ""

    def stack_index(self, layer: str) -> int:
        return self.order.index(layer) if layer in self.order else -1

    # --- vias

    def via_span(self, via: Node) -> tuple[str, str]:
        lays = via.first("layers")
        a = lays.atoms() if lays is not None else []
        return (a[0], a[1]) if len(a) >= 2 else ("F.Cu", "B.Cu")

    def via_on(self, via: Node, layer: str) -> bool:
        top, bottom = (self.stack_index(n) for n in self.via_span(via))
        i = self.stack_index(layer)
        return i >= 0 and min(top, bottom) <= i <= max(top, bottom)

    def via_flashes(self, via: Node, layer: str) -> bool:
        """PCB_VIA::FlashLayer, or a refusal where KiCad asks connectivity."""
        if not self.via_on(via, layer):
            return False
        mode, forced = _unconnected_mode(via)
        ends = self.via_span(via)
        if mode == "keep_all":
            return True
        if mode == "start_end_only":
            return layer in ends
        if mode == "remove_except_ends" and layer in ends:
            return True
        if layer in forced:
            return True
        raise ForgeError(
            f"{self.pcb}: the via at {self.where(via)} drops its copper on layers "
            f"nothing connects to, so whether it has copper on {layer} "
            "depends on what reaches it there, which kforge does not work out; "
            "in KiCad, set the via to keep all its layers"
        )

    def via_ring(self, via: Node, error: int, outside: bool) -> Ring:
        if (mode := _padstack_mode(via)) != "normal":
            raise ForgeError(
                f"{self.pcb}: the via at {self.where(via)} has a padstack in {mode} "
                "mode, a size for each layer, which kforge cannot read; set its "
                "padstack mode to normal in KiCad's via properties"
            )
        at = _xy(via, "at") or (0, 0)
        size = via.first("size")
        width = _nm(size.atom()) if size is not None and size.atoms() else 0
        return _circle(at, width // 2, error, outside)

    def where(self, node: Node) -> str:
        at = node.first("at") or node.first("start")
        return "(" + ", ".join(at.atoms()[:2]) + ")" if at is not None else "(?)"

    # --- tracks

    def track_ring(self, t: Node, error: int, outside: bool) -> Ring:
        s, e = _xy(t, "start") or (0, 0), _xy(t, "end") or (0, 0)
        w = t.first("width")
        width = _nm(w.atom()) if w is not None and w.atoms() else 0
        if t.head == "arc":
            return _arc_track(s, _xy(t, "mid") or s, e, width, error, outside)
        return _oval(s, e, width, error, outside)

    # --- pads

    def pad_flashes(self, pad: _Pad, layer: str) -> bool:
        """PAD::FlashLayer, or a refusal where KiCad asks connectivity."""
        node = _pad_node(pad)
        if not _on(pad.layers, layer, self.order):
            return False
        kind = node.atom(1) if len(node.atoms()) > 1 else ""
        shape = _pad_shape(node)
        oval, dx, dy = pad.drill
        if kind == "np_thru_hole" and pad.offset == (0, 0):
            if shape == "circle" and not oval and dx >= pad.size[0]:
                return False
            if shape == "oval" and oval and dx >= pad.size[0] and dy >= pad.size[1]:
                return False
        if kind != "thru_hole":
            return True
        mode, forced = _unconnected_mode(node)
        ends = ("F.Cu", "B.Cu")
        if mode == "keep_all":
            return True
        if mode == "start_end_only":
            return layer in ends
        if mode == "remove_except_ends" and layer in ends:
            return True
        if layer in forced:
            return True
        raise ForgeError(
            f"{pad.owner} drops its copper on layers nothing connects to, so "
            f"whether it has copper on {layer} depends on what reaches it there, "
            "which kforge does not work out; in KiCad, set the pad to keep all "
            "its layers"
        )

    def pad_polys(self, fp, pad: _Pad, error: int, outside: bool) -> list[Polygon]:
        """PAD::TransformShapeToPolygon: the pad's copper, on the board."""
        node = _pad_node(pad)
        pos = _moved(fp.pos, _rot(pad.pos, fp.rot))
        angle = pad.angle
        at = _moved(pos, _rot(pad.offset, angle)) if pad.offset != (0, 0) else pos
        sx, sy = pad.size
        dx, dy = sx // 2, sy // 2
        shape = _pad_shape(node)
        if shape in ("circle", "oval"):
            if dx == dy or shape == "circle":
                return [[_circle(at, dx, error, outside, PAD_MIN_SEGS)]]
            half = min(dx, dy)
            d = _rot((dx - half, dy - half), angle)
            ends = _sub(at, d), _moved(at, d)
            return [[_oval(*ends, half * 2, error, outside, PAD_MIN_SEGS)]]
        if shape in ("rect", "trapezoid"):
            ddx = _cdiv(pad.delta[0], 2) if shape == "trapezoid" else 0
            ddy = _cdiv(pad.delta[1], 2) if shape == "trapezoid" else 0
            return [[_trapezoid(at, pad.size, angle, ddx, ddy, error, outside)]]
        if shape in ("roundrect", "chamfered_rect"):
            ratio = _ratio(node, "roundrect_rratio", 0.25)
            radius = _kiround(min(sx, sy) * ratio)
            chamfers, cratio = 0, 0.0
            if shape == "chamfered_rect":
                cratio = _ratio(node, "chamfer_ratio", 0.2)
                chamfers = _chamfer_corners(node)
            ring = _round_chamfered(
                at, pad.size, angle, radius, cratio, chamfers, 0, error, outside
            )
            return [[ring]]
        if shape == "custom":
            return self.custom_pad(pad, at, angle, error, outside)
        raise ForgeError(
            f"{pad.owner}: a pad shaped {shape!r}, which kforge cannot read"
        )

    def custom_pad(self, pad: _Pad, at: Point, angle: float, error, outside):
        """A custom pad: its anchor and drawn shapes merged
        (MergePrimitivesAsPolygon, at the board's arc error), turned and
        placed, then grown by the error when it goes outside."""
        sx, sy = pad.size
        own = self.max_error
        if pad.anchor == "rect":
            x, y = _cdiv(-sx, 2), _cdiv(-sy, 2)
            anchor = [(x, y), (x + sx, y), (x + sx, y + sy), (x, y + sy)]
        else:
            anchor = _circle((0, 0), sx // 2, own, outside)
        drawn: list[Polygon] = []
        prims = _pad_node(pad).first("primitives")
        for prim in prims.items if prims is not None else []:
            if isinstance(prim, Node) and prim.head.startswith("gr_"):
                drawn += self.drawing(prim, lambda p: p, own, outside, pad.owner)
        merged = [[anchor]]
        if drawn:
            merged = [[ring] for ring in _fractured(_union(drawn) + merged)]
        placed = [[_place(ring, angle, at) for ring in poly] for poly in merged]
        if not outside:
            return placed
        grown: list[Polygon] = []
        for poly in placed:
            grown += _offset(poly, error, error)
        return [[ring] for ring in _fractured(grown)]

    # --- drawings

    def drawing(self, node: Node, move, error: int, outside: bool, owner: str):
        """EDA_SHAPE::TransformShapeToPolygon of a gr_* or fp_* drawing, each
        point passed through `move` (its footprint's placement)."""
        kind = node.head.split("_", 1)[1]
        for end in ("start_shape", "end_shape"):
            ending = node.first(end)
            if ending is not None and ending.atoms() and ending.atom() != "none":
                raise ForgeError(
                    f"{owner}: a {node.head} on copper with an arrow or other "
                    "line ending (KiCad 11), which kforge does not draw; take "
                    "the ending off, or draw it as a polygon"
                )
        width = _width(node)
        fill = _filled(node, kind)
        if width <= 0 and not fill:
            raise ForgeError(
                f"{owner}: a {node.head} on copper with no line width, which KiCad "
                "draws at a default width kforge does not know; give it a width"
            )
        if kind == "line":
            s, e = _xy(node, "start"), _xy(node, "end")
            return [[_oval(move(s), move(e), width, error, outside)]]
        if kind == "circle":
            c, e = move(_xy(node, "center")), move(_xy(node, "end"))
            r = max(1, _norm(e[0] - c[0], e[1] - c[1]))
            if fill:
                return [[_circle(c, r + width // 2, error, outside)]]
            return [[_ring(c, r, width, error, outside)]]
        if kind == "rect":
            radius = node.first("radius")
            if radius is not None and radius.atoms() and float(radius.atom()) != 0:
                raise ForgeError(
                    f"{owner}: a rectangle with rounded corners drawn on copper, "
                    "which kforge cannot draw as KiCad does; draw it as a polygon"
                )
            a, b = _xy(node, "start") or (0, 0), _xy(node, "end") or (0, 0)
            corners = [a, (b[0], a[1]), b, (a[0], b[1])]
            corners = [move(p) for p in corners]
            if not _square_on(corners):
                raise ForgeError(
                    f"{owner}: a rectangle drawn on copper at an angle off a "
                    "quarter turn, which kforge cannot draw as KiCad does; draw "
                    "it as a polygon"
                )
            out: list[Polygon] = [[corners]] if fill else []
            if width > 0 or not fill:
                for i in range(4):
                    out.append(
                        [_oval(corners[i], corners[(i + 1) % 4], width, error, outside)]
                    )
            return out
        if kind == "poly":
            pts = [move(p) for p in _pts(node, owner)]
            if len(pts) < 2:
                return []
            if fill:
                if width > 0:
                    grow = width // 2 + (error if outside else 0)
                    return _offset([pts], grow, error)
                return [[pts]]
            return [
                [_oval(pts[i], pts[(i + 1) % len(pts)], width, error, outside)]
                for i in range(len(pts))
            ]
        what = {"arc": "an arc", "curve": "a Bezier curve"}.get(kind, f"a {node.head}")
        raise ForgeError(
            f"{owner}: {what} drawn on copper, which kforge cannot draw as KiCad "
            "does; draw it with straight lines or a polygon"
        )


def _square_on(corners: list[Point]) -> bool:
    a, b, c, d = corners
    return (
        a[1] == b[1]
        and c[1] == d[1]
        and a[0] == d[0]
        and b[0] == c[0]
        or (a[0] == b[0] and c[0] == d[0] and a[1] == d[1] and b[1] == c[1])
    )


def _ring(c: Point, r: int, width: int, error: int, outside: bool) -> Ring:
    """TransformRingToPolygon: a circle's stroke, fractured."""
    inner = r - width // 2
    outer = inner + width
    if inner <= 0:
        return _circle(c, r + width // 2, error, outside)
    hole = _circle(c, inner, error, not outside)
    return _fractured([[_circle(c, outer, error, outside), hole]])[0]


def _width(node: Node) -> int:
    stroke = node.first("stroke")
    w = (stroke or node).first("width")
    return _nm(w.atom()) if w is not None and w.atoms() else 0


def _filled(node: Node, kind: str) -> bool:
    """Is the drawing solid copper? KiCad reads (fill yes|solid) and hatched
    fills as solid here; with no (fill ...), a rectangle or circle of no
    width, or a polygon, is solid."""
    fill = node.first("fill")
    if fill is not None:
        words = fill.atoms() or [i.head for i in fill.items if isinstance(i, Node)]
        return bool(words) and words[0] not in ("none", "no")
    if kind == "poly":
        return True
    return kind in ("rect", "circle") and _width(node) == 0


def _pad_shape(node: Node) -> str:
    """The pad's shape as KiCad reads it: a chamfer ratio above 0 or any
    chamfered corner makes it a chamfered rectangle."""
    atoms = node.atoms()
    shape = atoms[2] if len(atoms) > 2 else ""
    ratio = node.first("chamfer_ratio")
    if ratio is not None and ratio.atoms() and float(ratio.atom()) > 0:
        return "chamfered_rect"
    if _chamfer_corners(node):
        return "chamfered_rect"
    return shape


def _ratio(node: Node, head: str, default: float) -> float:
    r = node.first(head)
    return float(r.atom()) if r is not None and r.atoms() else default


def _chamfer_corners(node: Node) -> int:
    c = node.first("chamfer")
    return sum(_CHAMFERS.get(w, 0) for w in c.atoms()) if c is not None else 0


# --- what the checks read ----------------------------------------------------------


def net_copper(pcb: Path, wanted: list[tuple[str, str]]) -> dict:
    """Each (net, layer)'s copper as KiCad's connection-width DRC merges and
    fractures it, as the SWIG copper mode reported it: {"epsilon",
    "max_error", "sets": [{"net", "layer", "chains"}]}."""
    board = _Board(pcb)
    sets = []
    for net, name in wanted:
        layer = board.layer(name)
        polys: list[Polygon] = []
        for zone, owner in board.zones():
            if board.net(zone) == net:
                polys += board.fill(zone, layer, owner)
        # In the order KiCad 11 gathers them: zones, then the tracks and vias
        # as the file lists them, then pads.
        for t in board.tracks():
            if board.net(t) != net:
                continue
            if t.head == "via":
                if board.via_flashes(t, layer):
                    polys.append([board.via_ring(t, ARC_HIGH_DEF, True)])
            elif _track_layer(t) == layer:
                polys.append([board.track_ring(t, ARC_HIGH_DEF, True)])
        for fp in board.footprints:
            for pad in fp.pads:
                if pad.net == net and board.pad_flashes(pad, layer):
                    polys += board.pad_polys(fp, pad, ARC_HIGH_DEF, True)
        chains = [[list(p) for p in ring] for ring in _fractured(polys)]
        sets.append({"net": net, "layer": name, "chains": chains})
    return {"epsilon": DRC_EPSILON, "max_error": board.max_error, "sets": sets}


# Copper-layer items layer_copper draws; any other drawing on copper (text,
# a dimension, a table, a barcode, a picture) is refused.
_DRAWN = {"line", "arc", "circle", "rect", "poly", "curve"}


def layer_copper(pcb: Path, layers: list[str]) -> dict[str, list[list[list[int]]]]:
    """All copper on each layer as KiCad's copper-sliver DRC merges it, outer
    outlines only, as the SWIG layer_copper mode reported it."""
    board = _Board(pcb)
    out = {}
    for name in layers:
        layer = board.layer(name)
        polys: list[Polygon] = []
        error = ARC_LOW_DEF
        for t in board.tracks():
            if t.head == "via":
                if board.via_on(t, layer):
                    polys.append([board.via_ring(t, error, False)])
            elif _track_layer(t) == layer:
                polys.append([board.track_ring(t, error, False)])
        for node in board.root.items:
            if (
                isinstance(node, Node)
                and _drawing(node, "gr_")
                and _on_copper(node, layer)
            ):
                polys += _drawn(board, node, lambda p: p, f"{pcb}: the board")
        for zone, owner in board.zones():
            polys += board.fill(zone, layer, owner)
        for fp in board.footprints:
            for prop in fp.node.all("property"):
                if _on_copper(prop, layer):
                    raise ForgeError(
                        f"{fp.owner}: its {prop.atom() if prop.atoms() else ''} "
                        f"field is on {layer}, and kforge does not draw text as "
                        "KiCad does; move the field off copper"
                    )
            for pad in fp.pads:
                if pad.drill[1] > 0 and pad.drill[2] > 0 or _on(pad.layers, layer, []):
                    polys += board.pad_polys(fp, pad, error, False)

            def move(p, fp=fp):
                return _moved(_rot(p, fp.rot), fp.pos)

            for node in fp.node.items:
                if not isinstance(node, Node) or not _drawing(node, "fp_"):
                    continue
                if _on_copper(node, layer):
                    polys += _drawn(board, node, move, fp.owner)
        out[name] = [[list(p) for p in poly[0]] for poly in _union(polys)]
    return out


# Drawings that are not gr_* or fp_*, which the sliver check draws on copper.
_OTHER_DRAWINGS = {"dimension", "target", "table", "barcode"}


def _drawing(node: Node, prefix: str) -> bool:
    return node.head.startswith(prefix) or node.head in _OTHER_DRAWINGS


def _pad_node(pad: _Pad) -> Node:
    """The (pad ...) itself, which layout._pad always keeps."""
    if pad.node is None:
        raise ForgeError(f"{pad.owner}: a pad kforge read without its file text")
    return pad.node


def _track_layer(track: Node) -> str:
    lay = track.first("layer")
    return lay.atom() if lay is not None and lay.atoms() else ""


def _on_copper(node: Node, layer: str) -> bool:
    lay = node.first("layer")
    if lay is None or not lay.atoms():
        lays = node.first("layers")
        return lays is not None and _on(lays.atoms(), layer, [])
    return lay.atom() == layer


def _drawn(board: _Board, node: Node, move, owner: str) -> list[Polygon]:
    """A drawing on copper, or a refusal for one kforge does not draw."""
    kind = node.head.split("_", 1)[1] if "_" in node.head else ""
    if node.head[:3] in ("gr_", "fp_") and kind in _DRAWN:
        return board.drawing(node, move, ARC_LOW_DEF, False, owner)
    what = node.head.replace("_", " ")
    raise ForgeError(
        f"{owner}: a {what} on copper, which kforge does not draw as KiCad "
        "does; move it off copper, or draw it as lines or a polygon"
    )
