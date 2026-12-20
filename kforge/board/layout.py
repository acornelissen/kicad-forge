"""The geometry kforge board place packs against, read from the board file.

It used to come from pcbnew (a SWIG mode in _swig39.py). It is worked out
here the way pcbnew works it out, so board place needs no KiCad at all and
reads a KiCad 11 board as it reads a KiCad 10 one:

  * The outline as BOARD::GetBoardPolygonOutlines builds it: every
    Edge.Cuts shape chained end to end within 0.01 mm, an arc or circle
    split into chords at the board's arc error (SHAPE_ARC::ConvertToPolyline),
    contours nested inside another an odd number of times cut out, and a
    footprint's own closed Edge.Cuts outline a hole when its pads lie
    outside it or it draws more than one.
  * A courtyard as FOOTPRINT::BuildCourtyardCaches builds it: chained
    within 0.02 mm, arcs at 0.005 mm, then shrunk by 0.005 mm.
  * A pad's box as PAD::GetBoundingBox gives it: its shape at its angle
    (a custom pad's anchor and primitives), with its hole.
  * A two-pad part at each side and quarter turn as a copy flipped top to
    bottom and turned the way kforge board sync places it.

Everything is in KiCad's nanometres until the last step, which converts to
the outline drawing's frame (mm, y up) as the SWIG mode did, rounded to
0.1 um. Polygon work is Clipper's (pyclipper), as KiCad's is.
"""

from __future__ import annotations

import math
import sys
from collections import Counter
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import pyclipper

from kforge import ForgeError
from kforge.board.place import Layout, _inside
from kforge.board.project import kept_frame
from kforge.model.from_pcb import (
    _check_version,
    _forbids,
    _net,
    _net_names,
    _rule_areas,
    _tracks,
    _vias,
    load_project_rules,
    placement,
)
from kforge.sexpr import Node, parse_file

Point = tuple[int, int]

ARC_ERROR = 5000  # nm: KiCad's default arc error, and a courtyard's always
OUTLINE_EPSILON = 10_000  # nm: Edge.Cuts ends this close join
COURTYARD_EPSILON = 20_000  # nm: courtyard ends this close join
COURTYARD_WIDTH = 50_000  # nm: KiCad's DEFAULT_COURTYARD_WIDTH
SIDES = (("F", "F.Cu"), ("B", "B.Cu"))


def _kiround(v: float) -> int:
    """Round half away from zero, as KiCad's KiROUND does."""
    return int(math.copysign(math.floor(abs(v) + 0.5), v))


def _nm(mm) -> int:
    """A length in the file (mm, as text or a number) in KiCad's units."""
    return _kiround(float(mm) * 1e6)


def _rotate(p: Point, deg: float) -> Point:
    """p turned by `deg` about the origin, as KiCad's RotatePoint turns it:
    exact at quarter turns, rounded to the nanometre otherwise."""
    x, y = p
    a = deg % 360.0
    if a == 0:
        return x, y
    if a == 90:
        return y, -x
    if a == 180:
        return -x, -y
    if a == 270:
        return -y, x
    s, c = math.sin(math.radians(a)), math.cos(math.radians(a))
    return _kiround(y * s + x * c), _kiround(y * c - x * s)


def _normalize180(deg: float) -> float:
    while deg <= -180.0:
        deg += 360.0
    while deg > 180.0:
        deg -= 360.0
    return deg


def _add(a: Point, b: Point) -> Point:
    return a[0] + b[0], a[1] + b[1]


def _xy(node: Node, head: str) -> Point | None:
    c = node.first(head)
    if c is None or len(c.atoms()) < 2:
        return None
    return _nm(c.atom(0)), _nm(c.atom(1))


def _pts(node: Node, owner: str) -> list[Point]:
    """The points of a poly or curve. KiCad also allows an arc among them,
    which kforge does not read: it refuses rather than drop the arc."""
    pts = node.first("pts")
    if pts is not None and pts.first("arc") is not None:
        on = f" on {_layer(node)}" if node.first("layer") is not None else ""
        raise ForgeError(
            f"{owner}: its {node.head}{on} has an arc among its "
            "points, which kforge cannot read; in KiCad, redraw it with "
            "straight sides only (a drawing can take the arc as its own shape)"
        )
    return [
        (_nm(xy.atom(0)), _nm(xy.atom(1)))
        for xy in (pts.all("xy") if pts else [])
        if len(xy.atoms()) >= 2
    ]


# --- shapes and the contours KiCad chains them into ---------------------------
#
# A shape is a tuple: ("seg", a, b), ("arc", start, mid, end),
# ("circle", centre, radius) or ("poly", [points]), in nanometres.


def _layer(node: Node) -> str:
    lay = node.first("layer")
    return lay.atom() if lay is not None and lay.atoms() else "no layer"


def _shape(node: Node, move, owner: str) -> tuple | None:
    """A gr_* or fp_* drawing as a shape, each point passed through `move`
    (the footprint's placement, or nothing for the board's own). `owner`
    names the board or part it belongs to in a refusal."""
    kind = node.head.split("_", 1)[1]
    if kind in ("line", "arc", "curve"):
        ends = [_xy(node, h) for h in ("start", "end")]
        if kind == "curve":
            # A Bezier: its control points (start, two handles, end) as a
            # polyline at 32 steps, far finer than any board edge needs.
            ctrl = _pts(node, owner)
            if len(ctrl) != 4:
                return None
            pts = [move(p) for p in _bezier(ctrl)]
            return ("poly_open", pts)
        if kind == "arc":
            mid = _xy(node, "mid")
            if not (ends[0] and mid and ends[1]):
                return None
            return ("arc", move(ends[0]), move(mid), move(ends[1]))
        if not (ends[0] and ends[1]):
            return None
        return ("seg", move(ends[0]), move(ends[1]))
    if kind == "circle":
        c, e = _xy(node, "center"), _xy(node, "end")
        if not (c and e):
            return None
        c, e = move(c), move(e)
        return ("circle", c, _kiround(math.dist(c, e)))
    if kind == "rect":
        a, b = _xy(node, "start"), _xy(node, "end")
        if not (a and b):
            return None
        return ("poly", [move(p) for p in (a, (b[0], a[1]), b, (a[0], b[1]))])
    if kind == "poly":
        pts = [move(p) for p in _pts(node, owner)]
        return ("poly", pts) if len(pts) >= 3 else None
    return None


def _bezier(ctrl: list[Point], steps: int = 32) -> list[Point]:
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = ctrl
    out = []
    for i in range(steps + 1):
        t = i / steps
        u = 1 - t
        out.append(
            (
                _kiround(
                    u**3 * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t**3 * x3
                ),
                _kiround(
                    u**3 * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t**3 * y3
                ),
            )
        )
    return out


def _arc_centre(s: Point, m: Point, e: Point) -> Point | None:
    """The centre of the arc through s, m and e, as KiCad's CalcArcCenter
    finds it: from the two chords' slopes, then moved to a round 0.1 or
    0.01 um when that is within the rounding error of the points. Without
    the move a 1 mm board corner came out 0.2 um off pcbnew's. None for
    three points on a line."""
    eps = sys.float_info.epsilon
    (sx, sy), (mx, my), (ex, ey) = s, m, e
    if max(sx, mx, ex) - min(sx, mx, ex) < 5 and max(sy, my, ey) - min(sy, my, ey) < 5:
        return _kiround((sx + mx + ex) / 3), _kiround((sy + my + ey) / 3)
    dy21, dx21, dy32, dx32 = my - sy, mx - sx, ey - my, ex - mx
    if (dx21 == 0 and dy32 == 0) or (dy21 == 0 and dx32 == 0):
        return _kiround((sx + ex) / 2), _kiround((sy + ey) / 2)
    dx21 = dx21 or eps
    dx32 = dx32 or -eps
    a_slope, b_slope = dy21 / dx21, dy32 / dx32
    # The slopes' rounding error. A level chord's is infinite, as in C++.
    da = a_slope * math.hypot(_div(0.5, dy21), _div(0.5, dx21))
    db = b_slope * math.hypot(_div(0.5, dy32), _div(0.5, dx32))
    if a_slope == b_slope:
        if s == e:
            return _kiround((sx + mx) / 2), _kiround((sy + my) / 2)
        return None
    a_slope = a_slope or 1e-10
    b_slope = b_slope or 1e-10
    h = math.sqrt(0.5)

    def rel(*terms):
        return math.sqrt(sum(t * t for t in terms))

    ab = a_slope * b_slope * (sy - ey)
    dab = ab * rel(da / a_slope, db / b_slope, _div(h, sy - ey))
    bx = b_slope * (sx + mx)
    dbx = bx * rel(db / b_slope, _div(h, sx + mx))
    ax = a_slope * (mx + ex)
    dax = ax * rel(da / a_slope, _div(h, mx + ex))
    twice = 2 * (b_slope - a_slope)
    dtwice = 2 * math.hypot(db, da)
    num_x = ab + bx - ax
    dnum_x = rel(dab, dbx, dax)
    cx = num_x / twice
    dcx = cx * rel(_div(dnum_x, num_x), dtwice / twice)
    num_y = (sx + mx) / 2.0 - cx
    dnum_y = math.sqrt(1.0 / 8.0 + dcx * dcx)
    first = num_y / a_slope
    dfirst = first * rel(_div(dnum_y, num_y), da / a_slope)
    cy = first + (sy + my) / 2.0
    dcy = math.sqrt(dfirst * dfirst + 1.0 / 8.0)
    for step in (100.0, 10.0):
        rx = math.floor((cx + step / 2) / step) * step
        ry = math.floor((cy + step / 2) / step) * step
        if abs(rx - cx) < dcx and abs(ry - cy) < dcy:
            cx, cy = rx, ry
            break
    return _kiround(cx), _kiround(cy)


def _div(a: float, b: float) -> float:
    """a / b as C++ divides doubles: by zero is infinite, not an error."""
    if b == 0:
        return math.copysign(math.inf, a) if a else math.nan
    return a / b


def _segments_for(radius: int, max_error: int, degrees: float) -> int:
    """KiCad's GetArcToSegmentCount."""
    radius, max_error = max(1, radius), max(1, max_error)
    step = math.degrees(math.acos(1.0 - max_error / radius)) * 2
    step = min(360.0 / 8, step)
    return max(_kiround(abs(degrees) / step), 2)


def _chord_error(radius: int, segments: int) -> int:
    """KiCad's CircleToEndSegmentDeltaRadius."""
    segments = max(segments, 3)
    return _kiround(abs(radius * (1 - 1 / math.cos(math.pi / segments))))


def _seg_dist(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    if dx == dy == 0:
        return math.dist(p, a)
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _arc_polyline(
    s: Point, m: Point, e: Point, max_error: int, centre: Point | None = None
) -> list[Point]:
    """An arc as KiCad's SHAPE_ARC::ConvertToPolyline gives it: its ends
    exact, the chords between straddling the curve by half the error each
    side. A full circle has s == e and its centre given."""
    c = centre or _arc_centre(s, m, e)
    if c is None:
        return [s, e]
    r = math.dist(s, c)
    start = math.degrees(math.atan2(s[1] - c[1], s[0] - c[0]))
    if s == e:
        sweep = 360.0
    else:
        sweep = math.degrees(math.atan2(e[1] - c[1], e[0] - c[0])) - start
        ccw = (e[0] - m[0]) * (s[1] - m[1]) - (e[1] - m[1]) * (s[0] - m[0]) > 0
        if ccw and sweep < 0:
            sweep += 360.0
        elif not ccw and sweep > 0:
            sweep -= 360.0
    half = max(1.0, max_error / 2.0)
    if r < half or _seg_dist(m, s, e) < half:
        n, error = 0, r
    else:
        n = _segments_for(int(r), max_error, sweep)
        error = _chord_error(int(r), int(n * 360.0 / abs(sweep)))
    r += error / 2
    out = [s]
    for i in range(1, 2 * n, 2):
        a = math.radians(start + sweep * i / (2 * n))
        out.append((_kiround(c[0] + r * math.cos(a)), _kiround(c[1] + r * math.sin(a))))
    out.append(e)
    return out


def _ends(shape: tuple) -> tuple[Point, Point]:
    if shape[0] == "poly_open":
        return shape[1][0], shape[1][-1]
    return shape[1], shape[-1]


def _near(a: Point, b: Point, eps: int) -> bool:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 <= eps * eps


def _closer_to_first(ref: Point, first: Point, second: Point) -> bool:
    return math.dist(ref, first) < math.dist(ref, second)


def _append(chain: list[Point], pts: list[Point]) -> None:
    for p in pts:
        if not chain or chain[-1] != p:
            chain.append(p)


def _contours(
    shapes: list[tuple], max_error: int, eps: int
) -> list[list[Point]] | None:
    """Every closed contour the shapes make, as KiCad's
    ConvertOutlineToPolygon chains them, or None when one does not close."""
    out: list[list[Point]] = []
    for s in shapes:
        if s[0] == "poly":
            out.append(list(s[1]))
        elif s[0] == "circle":
            c, r = s[1], s[2]
            start, opposite = (c[0] + r, c[1]), (c[0] - r, c[1])
            out.append(_arc_polyline(start, opposite, start, max_error, centre=c)[:-1])
    opened = [s for s in shapes if s[0] in ("seg", "arc", "poly_open")]
    used: set[int] = set()

    def neighbour(at: Point, current: int) -> int | None:
        best = None
        for i, s in enumerate(opened):
            if i == current or i in used:
                continue
            for k, p in enumerate(_ends(s)):
                d = (p[0] - at[0]) ** 2 + (p[1] - at[1]) ** 2
                if d <= eps * eps and (best is None or (d, 2 * i + k) < best[0]):
                    best = ((d, 2 * i + k), i)
        return best[1] if best else None

    for seed in range(len(opened)):
        if seed in used:
            continue
        used.add(seed)
        chain = [seed]
        front, back = _ends(opened[seed])
        for forward in (True, False):
            current = chain[-1] if forward else chain[0]
            at = back if forward else front
            while (nxt := neighbour(at, current)) is not None:
                used.add(nxt)
                chain.insert(len(chain) if forward else 0, nxt)
                a, b = _ends(opened[nxt])
                at = b if _closer_to_first(at, a, b) else a
                current = nxt
            if forward:
                back = at
            else:
                front = at
        contour = _walk([opened[i] for i in chain], max_error, eps)
        if contour is None:
            return None
        out.append(contour)
    return out


def _walk(chain: list[tuple], max_error: int, eps: int) -> list[Point] | None:
    """The points of one chain of open shapes, closed, or None when its ends
    do not meet."""
    if len(chain) > 1:
        a, b = _ends(chain[0])
        n0, n1 = _ends(chain[1])

        def gap(p):
            return min(math.dist(p, n0), math.dist(p, n1))

        at = b if gap(a) <= gap(b) else a
    else:
        at = _ends(chain[0])[0]
    pts = [at]
    last_arc = None  # where the last shape, if an arc, began, and its mid
    for shape in chain:
        a, b = _ends(shape)
        if shape[0] == "arc":
            if not _near(at, a, eps) and not _near(at, b, eps):
                continue
            if _closer_to_first(at, b, a):
                a, b = b, a
            last_arc = (len(pts) - 1, at, shape[2])
            _append(pts, _arc_polyline(at, shape[2], b, max_error))
            at = b
            continue
        last_arc = None
        if shape[0] == "poly_open":
            run = shape[1] if _closer_to_first(at, a, b) else shape[1][::-1]
            _append(pts, run[1:])
            at = run[-1]
        else:
            at = b if _closer_to_first(at, a, b) else a
            _append(pts, [at])
    if not _near(pts[0], pts[-1], eps):
        return None
    if pts[0] != pts[-1] and len(pts) > 2:
        if last_arc is not None:
            # The last arc is redrawn to end on the first point.
            begin, start, mid = last_arc
            del pts[begin + 1 :]
            _append(pts, _arc_polyline(start, mid, pts[0], max_error))
        else:
            pts[-1] = pts[0]
    while len(pts) > 1 and pts[-1] == pts[0]:
        pts.pop()
    return pts


# --- polygon sets, on Clipper -------------------------------------------------


def _clip(subject, clip, op) -> list[list[Point]]:
    """A boolean of two sets of closed paths, NonZero as KiCad's are."""
    if not subject:
        return []
    c = pyclipper.Pyclipper()
    c.AddPaths(subject, pyclipper.PT_SUBJECT, True)
    if clip:
        c.AddPaths(clip, pyclipper.PT_CLIP, True)
    return c.Execute(op, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)


def _union(paths) -> list[list[Point]]:
    return _clip([_ccw(p) for p in paths if len(p) >= 3], [], pyclipper.CT_UNION)


def _ccw(path: list[Point]) -> list[Point]:
    """The path turned the way Clipper counts as filled."""
    return path if pyclipper.Orientation(path) else path[::-1]


def _area(paths) -> float:
    return sum(pyclipper.Area(p) for p in paths)


def _region(contours: list[list[Point]]) -> tuple[list[list[Point]], int]:
    """The area the contours enclose, and how many outlines KiCad counts
    in it: a contour inside an odd number of others is a cutout, one
    inside an even number an outline or an island (doConvertOutlineToPolygon).
    A nested contour that crosses another is a cutout whatever its depth."""
    contours = [c for c in contours if len(c) >= 3]
    depth = [
        sum(1 for j, o in enumerate(contours) if j != i and _inside(o, *c[0]))
        for i, c in enumerate(contours)
    ]

    def crosses(i: int) -> bool:
        mine = _union([contours[i]])
        whole = _area(mine)
        for j, o in enumerate(contours):
            if j == i:
                continue
            common = _area(_clip(mine, [_ccw(o)], pyclipper.CT_INTERSECTION))
            if 0 < common < whole:
                return True
        return False

    outlines = [c for c, d in zip(contours, depth) if d == 0]
    cutouts, islands = [], []
    for i, (c, d) in enumerate(zip(contours, depth)):
        if d % 2:
            cutouts.append(c)
        elif d:
            (cutouts if crosses(i) else islands).append(c)
    region = _union(outlines)
    if cutouts:
        region = _clip(region, _union(cutouts), pyclipper.CT_DIFFERENCE)
    if islands:
        region = _clip(region + _union(islands), [], pyclipper.CT_UNION)
    return region, len(outlines) + len(islands)


def _rings(region) -> tuple[list[list[Point]], list[list[Point]]]:
    """A region's outlines and holes, as SHAPE_POLY_SET keeps them."""
    if not region:
        return [], []
    c = pyclipper.Pyclipper()
    c.AddPaths(region, pyclipper.PT_SUBJECT, True)
    tree = c.Execute2(pyclipper.CT_UNION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO)
    outlines, holes = [], []

    def walk(node) -> None:
        for child in node.Childs:
            (holes if child.IsHole else outlines).append(
                [(int(x), int(y)) for x, y in child.Contour]
            )
            walk(child)

    walk(tree)
    return outlines, holes


def _bbox(points) -> tuple[int, int, int, int]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


# --- footprints and pads ------------------------------------------------------


@dataclass
class _Pad:
    """A pad as the board file has it. `pos` is its place in the footprint;
    `angle` its orientation on the board, its footprint's turn included."""

    number: str
    net: str
    layers: tuple[str, ...]
    pos: Point
    angle: float
    shape: str
    size: Point
    rratio: float = 0.0
    delta: Point = (0, 0)
    offset: Point = (0, 0)
    drill: tuple[bool, int, int] = (False, 0, 0)  # oval?, x, y
    anchor: str = "circle"
    primitives: list[tuple] = field(default_factory=list)  # (shape, line width)
    owner: str = ""  # the board and part, to name the pad in a refusal
    node: Node | None = None  # the (pad ...) itself, for what else is read of it

    def on(self, copper: str) -> bool:
        return any(lay in (copper, "*.Cu", "F&B.Cu") for lay in self.layers)


def _padstack_mode(node: Node) -> str:
    """A pad's or via's padstack mode: "normal" (one shape on every copper
    layer) when the file names none."""
    stack = node.first("padstack")
    mode = stack.first("mode") if stack is not None else None
    return mode.atom() if mode is not None and mode.atoms() else "normal"


def _pad(node: Node, names: dict[str, str], part: str) -> _Pad:
    atoms = node.atoms()
    owner = f"{part} pad {atoms[0] if atoms else '?'}"
    if (mode := _padstack_mode(node)) != "normal":
        raise ForgeError(
            f"{owner} has a padstack in {mode} mode, a shape for each layer, "
            "which kforge cannot read; set the pad's padstack mode to normal "
            "in KiCad's pad properties"
        )
    at = node.first("at")
    a = at.atoms() if at else []
    size = _xy(node, "size") or (0, 0)
    pad = _Pad(
        number=atoms[0] if atoms else "",
        net=_net(node.first("net"), names) or "",
        layers=tuple(lay.atoms()) if (lay := node.first("layers")) else (),
        pos=(_nm(a[0]), _nm(a[1])) if len(a) >= 2 else (0, 0),
        angle=float(a[2]) if len(a) > 2 else 0.0,
        shape=atoms[2] if len(atoms) > 2 else "",
        size=size,
        owner=owner,
        node=node,
    )
    if (r := node.first("roundrect_rratio")) and r.atoms():
        pad.rratio = float(r.atom())
    pad.delta = _xy(node, "rect_delta") or (0, 0)
    drill = node.first("drill")
    if drill is not None:
        words = drill.atoms()
        oval = bool(words) and words[0] == "oval"
        sizes = [_nm(w) for w in words if w != "oval"]
        if sizes:
            pad.drill = (
                oval,
                sizes[0],
                sizes[1] if oval and len(sizes) > 1 else sizes[0],
            )
        pad.offset = _xy(drill, "offset") or (0, 0)
    options = node.first("options")
    anchor = options.first("anchor") if options else None
    if anchor is not None and anchor.atoms():
        pad.anchor = anchor.atom()
    prims = node.first("primitives")
    for p in prims.items if prims else []:
        if not isinstance(p, Node) or not p.head.startswith("gr_"):
            continue
        shape = _shape(p, lambda q: q, owner)
        if shape is not None:
            pad.primitives.append((shape, _width(p)))
    return pad


def _merge(box, other):
    if box is None:
        return other
    return (
        min(box[0], other[0]),
        min(box[1], other[1]),
        max(box[2], other[2]),
        max(box[3], other[3]),
    )


def _dot(p: Point):
    return p[0], p[1], p[0], p[1]


def _grow(box, by: int):
    return box[0] - by, box[1] - by, box[2] + by, box[3] + by


def _pad_box(pad: _Pad, pos: Point, angle: float, mirrored: bool):
    """The pad's box on the board (PAD::GetBoundingBox): at `pos` and
    `angle`, its own geometry mirrored top to bottom when `mirrored`."""
    offset = (pad.offset[0], -pad.offset[1]) if mirrored else pad.offset
    centre = _add(pos, _rotate(offset, angle)) if offset != (0, 0) else pos
    sx, sy = pad.size
    shape = pad.shape
    if shape == "chamfered_rect" and angle % 90:
        # Its box is the whole rectangle's, which is exact only square on.
        raise ForgeError(
            f"{pad.owner}: a chamfered pad at {angle:g} degrees, which kforge "
            "cannot measure; turn its part to a multiple of 90 degrees, or "
            "make the pad a plain rectangle"
        )
    if shape == "custom":
        shape = "rect" if pad.anchor == "rect" else "circle"
    if shape == "oval" and sx == sy:
        shape = "circle"
    if shape == "circle":
        box = _grow(_dot(centre), sx // 2)
    elif shape == "oval":
        hw = min(sx // 2, sy // 2)
        hl = _rotate((sx // 2 - hw, sy // 2 - hw), angle)
        box = _grow(
            _bbox([_add(centre, hl), (centre[0] - hl[0], centre[1] - hl[1])]), hw
        )
    else:
        r = _kiround(min(sx, sy) * pad.rratio) if shape == "roundrect" else 0
        hx, hy = sx // 2 - r, sy // 2 - r
        dx, dy = (0, 0)
        if shape == "trapezoid":
            dx, dy = int(pad.delta[0] / 2), int(pad.delta[1] / 2)
        if r and hx < 100 and hy < 100:
            box = _grow(_dot(centre), r)
        else:
            corners = [
                (-hx - dy, hy + dx),
                (hx + dy, hy - dx),
                (hx - dy, -hy + dx),
                (-hx + dy, -hy - dx),
            ]
            box = _grow(_bbox([_add(centre, _rotate(p, angle)) for p in corners]), r)
    if pad.shape == "custom":
        for prim, width in pad.primitives:
            box = _merge(box, _primitive_box(prim, width, centre, angle, mirrored))
    oval, dx, dy = pad.drill
    hw = min(dx // 2, dy // 2) if oval else dx // 2
    hl = _rotate((dx // 2 - hw, dy // 2 - hw), angle) if oval else (0, 0)
    hole = _bbox([_add(pos, hl), (pos[0] - hl[0], pos[1] - hl[1])])
    return _merge(box, _grow(hole, (2 * hw + 1) // 2))


def _primitive_box(prim, width, centre, angle, mirrored):
    """A custom pad's drawn shape's box, its line width included."""

    def place(p):
        if mirrored:
            p = (p[0], -p[1])
        return _add(centre, _rotate(p, angle))

    kind = prim[0]
    if kind == "circle":
        c = place(prim[1])
        r = prim[2] + (width // 2 if width else 0)
        return _grow(_dot(c), r)
    if kind == "arc":
        pts = _arc_polyline(place(prim[1]), place(prim[2]), place(prim[3]), 1000)
    elif kind in ("poly", "poly_open"):
        pts = [place(p) for p in prim[1]]
    else:
        pts = [place(prim[1]), place(prim[2])]
    return _grow(_bbox(pts), (width + 1) // 2 if width else 0)


@dataclass
class _Footprint:
    ref: str
    back: bool
    pos: Point
    rot: float
    locked: bool
    pads: list[_Pad]
    node: Node
    owner: str  # the board and the reference, to name it in a refusal

    def rel(self, local: Point) -> Point:
        """A point of the footprint, relative to its anchor on the board."""
        return _rotate(local, self.rot)

    def drawings(self, layer: str) -> list[Node]:
        return [
            n
            for head in (
                "fp_line",
                "fp_arc",
                "fp_circle",
                "fp_rect",
                "fp_poly",
                "fp_curve",
            )
            for n in self.node.all(head)
            if (lay := n.first("layer")) is not None
            and lay.atoms()
            and lay.atom() == layer
        ]


def _footprint(node: Node, names: dict[str, str], pcb: Path) -> _Footprint | None:
    """The footprint, or None for a drawing (no reference, no pads), which
    nothing is packed against. One with pads and no reference is refused,
    as kforge's board reader refuses it."""
    ref = node.properties().get("Reference")
    at = placement(node)
    if not ref:
        if node.first("pad") is None:
            return None
        where = f"({at[0]:g}, {at[1]:g})" if at else "an unknown place"
        raise ForgeError(
            f"{pcb}: footprint {node.atom() if node.atoms() else '?'} at {where} "
            "has pads and no reference; give it one in KiCad"
        )
    at = at or (0.0, 0.0, 0.0)
    layer = node.first("layer")
    lock = node.first("locked")
    return _Footprint(
        ref=ref,
        back=bool(layer and layer.atoms() and layer.atom() == "B.Cu"),
        pos=(_nm(at[0]), _nm(at[1])),
        rot=_normalize180(at[2]),
        locked=(lock is not None and lock.atoms() == ["yes"])
        or "locked" in node.atoms(),
        pads=[_pad(p, names, f"{pcb}: {ref}") for p in node.all("pad")],
        node=node,
        owner=f"{pcb}: {ref}",
    )


# --- the reader -----------------------------------------------------------------


class _Frame:
    """Board nanometres to the outline drawing's frame: mm, y up, from the
    origin a sync recorded for the board, rounded as the SWIG mode did."""

    def __init__(self, origin: Point):
        self.ox, self.oy = origin

    def pt(self, p: Point) -> list[float]:
        return [round((p[0] - self.ox) / 1e6, 4), round(-((p[1] - self.oy) / 1e6), 4)]

    def box(self, b) -> list[float]:
        a, c = self.pt((b[0], b[1])), self.pt((b[2], b[3]))
        return [min(a[0], c[0]), min(a[1], c[1]), max(a[0], c[0]), max(a[1], c[1])]


def _origin(root: Node, pcb: Path) -> Point:
    kept = kept_frame(pcb)
    if kept:
        return kept[0], kept[1]
    setup = root.first("setup")
    aux = setup.first("aux_axis_origin") if setup else None
    if aux is not None and len(aux.atoms()) >= 2:
        return _nm(aux.atom(0)), _nm(aux.atom(1))
    return 0, 0


def _edge(node: Node, move, owner: str) -> tuple | None:
    """An Edge.Cuts drawing as a shape. A rectangle with rounded corners
    is refused: KiCad cuts its corners as arcs, and kforge would cut them
    square. So is a Bezier: KiCad flattens it to a step count that follows
    its arc error, and kforge's fixed steps could be tens of microns off."""
    radius = node.first("radius")
    rounded = radius is not None and radius.atoms() and float(radius.atom()) != 0
    if node.head.endswith("_rect") and rounded:
        raise ForgeError(
            f"{owner}: its Edge.Cuts rectangle has rounded corners, which "
            "kforge cannot read; in KiCad, draw the outline as lines and "
            "arcs instead"
        )
    if node.head.endswith("_curve"):
        raise ForgeError(
            f"{owner}: its Edge.Cuts curve (a Bezier) is one kforge cannot "
            "read as KiCad does; in KiCad, draw the outline as lines and arcs "
            "instead"
        )
    return _shape(node, move, owner)


def _board_region(root: Node, footprints: list[_Footprint], max_error: int, pcb: Path):
    """The board's outline and holes (BuildBoardPolygonOutlines)."""
    board = [
        s
        for n in root.items
        if isinstance(n, Node) and n.head.startswith("gr_")
        if _layer(n) == "Edge.Cuts"
        if (s := _edge(n, lambda p: p, f"{pcb}: the board")) is not None
    ]
    fp_holes: list[list[Point]] = []
    for fp in footprints:
        shapes = [
            s
            for n in fp.drawings("Edge.Cuts")
            if (s := _edge(n, lambda p, fp=fp: _add(fp.pos, fp.rel(p)), fp.owner))
            is not None
        ]
        if not shapes:
            continue
        contours = _contours(shapes, max_error, OUTLINE_EPSILON)
        if contours is not None:
            region, count = _region(contours)
            if count > 1 or _copper_outside(fp, region):
                fp_holes += region
                continue
        board += shapes
    contours = _contours(board, max_error, OUTLINE_EPSILON) if board else None
    if contours is None:
        return [], []
    region, _ = _region(contours)
    if fp_holes:
        region = _clip(region, _union(fp_holes), pyclipper.CT_DIFFERENCE)
    return _rings(region)


def _copper_outside(fp: _Footprint, region) -> bool:
    """Is a pad of the footprint clear of its Edge.Cuts outline? (Its box
    stands for its shape.)"""
    for pad in fp.pads:
        x0, y0, x1, y1 = _pad_box(pad, _add(fp.pos, fp.rel(pad.pos)), pad.angle, False)
        rect = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        if not _clip(region, [rect], pyclipper.CT_INTERSECTION):
            return True
    return False


def _width(node: Node) -> int:
    stroke = node.first("stroke")
    w = (stroke or node).first("width")
    return _nm(w.atom()) if w is not None and w.atoms() else 0


def _courtyard(nodes: list[Node], move, owner: str):
    """The courtyard's box, each point passed through `move`, or None when
    it has none or it does not close. As FOOTPRINT::BuildCourtyardCaches
    builds it, shrunk by the arc error, and as its BBox measures it: grown
    by the line width most of its lines are drawn with (0.05 mm when that
    is 0). KiCad gives that width to its first outline only, and which
    outline comes first is Clipper's choice, so a courtyard of several
    outlines is refused."""
    shapes = [s for n in nodes if (s := _shape(n, move, owner)) is not None]
    if not shapes:
        return None
    contours = _contours(shapes, ARC_ERROR, COURTYARD_EPSILON)
    if contours is None:
        return None
    region, count = _region(contours)
    if not region:
        return None
    offset = pyclipper.PyclipperOffset(2.0)
    offset.AddPaths(region, pyclipper.JT_MITER, pyclipper.ET_CLOSEDPOLYGON)
    shrunk = offset.Execute(-ARC_ERROR)
    if not shrunk:
        return None
    if count > 1 or sum(1 for path in shrunk if pyclipper.Orientation(path)) > 1:
        raise ForgeError(
            f"{owner}: its courtyard is {max(count, 2)} separate outlines, "
            "which kforge cannot measure as KiCad does; in KiCad, join them "
            "into one outline round the part"
        )
    widths = Counter(_width(n) for n in nodes)
    # The most common width, the narrowest of equally common ones.
    width = min(widths, key=lambda w: (-widths[w], w)) or COURTYARD_WIDTH
    return _grow(_bbox([p for path in shrunk for p in path]), width)


def _turned(fp: _Footprint, flip: bool, turn: float):
    """Where a point relative to the footprint's anchor goes when a copy is
    flipped top to bottom (if `flip`), put at the origin and set to `turn`,
    as kforge board sync places it; and the turn it is given."""
    orient = _normalize180(-fp.rot) if flip else fp.rot
    change = turn - orient

    def move(rel: Point) -> Point:
        if flip:
            rel = (rel[0], -rel[1])
        return _rotate(rel, change)

    return move, change


def _part(fp: _Footprint, frame: _Frame) -> dict:
    pads = []
    for p in fp.pads:
        pos = _add(fp.pos, fp.rel(p.pos))
        pads.append(
            {
                "num": p.number,
                "net": p.net,
                "pos": frame.pt(pos),
                "box": frame.box(_pad_box(p, pos, p.angle, False)),
                "sides": [s for s, copper in SIDES if p.on(copper)],
            }
        )
    own = "B.CrtYd" if fp.back else "F.CrtYd"
    crt = _courtyard(fp.drawings(own), lambda q: _add(fp.pos, fp.rel(q)), fp.owner)
    part = {
        "side": "B" if fp.back else "F",
        "pos": frame.pt(fp.pos),
        "rot": fp.rot,
        "pads": pads,
        "box": frame.box(crt) if crt else None,
        "shapes": {},
        "locked": fp.locked,
    }
    if len(pads) == 2:
        part["shapes"] = _shapes(fp, frame)
    return part


def _shapes(fp: _Footprint, frame: _Frame) -> dict:
    """A two-pad part's pad offsets and packing box about its anchor, on
    each side at each quarter turn. The box is the courtyard and the pads
    together: imported footprints draw the courtyard round the body and
    leave the pads outside it, and packed by courtyard alone a part's pads
    landed on its neighbour's. With no courtyard, the pads grown by a
    courtyard's usual 0.25 mm."""
    zero = frame.pt((0, 0))
    courtyard = fp.drawings("B.CrtYd" if fp.back else "F.CrtYd")
    out: dict = {}
    for side in ("F", "B"):
        flip = (side == "B") != fp.back
        out[side] = {}
        for turn in (0, 90, 180, 270):
            move, change = _turned(fp, flip, float(turn))
            pads, boxes = {}, []
            for p in fp.pads:
                pos = move(fp.rel(p.pos))
                angle = (-p.angle if flip else p.angle) + change
                q = frame.pt(pos)
                pads[p.number] = [q[0] - zero[0], q[1] - zero[1]]
                boxes.append(frame.box(_pad_box(p, pos, angle, flip)))
            pad_box = [
                min(x[0] for x in boxes),
                min(x[1] for x in boxes),
                max(x[2] for x in boxes),
                max(x[3] for x in boxes),
            ]
            crt = _courtyard(courtyard, lambda q, move=move: move(fp.rel(q)), fp.owner)
            if crt is None:
                b = [pad_box[0] - 0.25, pad_box[1] - 0.25,
                     pad_box[2] + 0.25, pad_box[3] + 0.25]  # fmt: skip
            else:
                c = frame.box(crt)
                b = [min(c[0], pad_box[0]), min(c[1], pad_box[1]),
                     max(c[2], pad_box[2]), max(c[3], pad_box[3])]  # fmt: skip
            out[side][str(turn)] = {
                "pads": pads,
                "box": [b[0] - zero[0], b[1] - zero[1], b[2] - zero[0], b[3] - zero[1]],
            }
    return out


def read_layout(pcb: Path) -> Layout:
    """The board's geometry for packing, from the board file and its
    project (the frame sync recorded, the minimum clearance, the arc
    error)."""
    pcb = Path(pcb)
    root = parse_file(pcb)
    _check_version(root, pcb)
    pro = pcb.with_suffix(".kicad_pro")
    rules = load_project_rules(pro)[0] if pro.exists() else {}
    frame = _Frame(_origin(root, pcb))
    names = _net_names(root)
    footprints = [
        f for n in root.all("footprint") if (f := _footprint(n, names, pcb)) is not None
    ]

    outline, holes = _board_region(
        root, footprints, _nm(rules.get("max_error", 0.005)), pcb
    )
    for zone in root.all("zone"):
        polygon = zone.first("polygon")
        if "footprints" in _forbids(zone) and polygon is not None:
            name = zone.first("name")
            label = f" {name.atom()}" if name is not None and name.atoms() else ""
            _pts(polygon, f"{pcb}: the rule area{label}")
    keepouts: dict[str, list] = {"F": [], "B": []}
    for area in _rule_areas(root):
        if area.ref or "footprints" not in area.forbids:
            continue
        poly = [frame.pt((_nm(x), _nm(y))) for x, y in area.points]
        for side, copper in SIDES:
            if any(lay in (copper, "*.Cu", "F&B.Cu") for lay in area.layers):
                keepouts[side].append(poly)
    for via in root.all("via"):
        if (mode := _padstack_mode(via)) != "normal":
            at = via.first("at")
            where = " ".join(at.atoms()[:2]) if at is not None else "?"
            raise ForgeError(
                f"{pcb}: the via at ({where}) has a padstack in {mode} mode, a "
                "size for each layer, which kforge cannot read; set its "
                "padstack mode to normal in KiCad's via properties"
            )
    vias = []
    for v in _vias(root):
        # Which outer layers it reaches: a laser via between F.Cu and
        # In1.Cu is no obstacle to a part on the back.
        sides = [s for s, copper in SIDES if copper in (v.top_layer, v.bottom_layer)]
        d = round(_nm(v.size_mm) / 1e6, 4)
        vias.append(frame.pt((_nm(v.x_mm), _nm(v.y_mm))) + [d, sides])
    # Tracks on the outer layers, each as its straight run; an arc as the
    # two chords through its middle, which is close enough to keep a pad off.
    tracks = []
    for t in _tracks(root):
        side = {"F.Cu": "F", "B.Cu": "B"}.get(t.layer)
        if side is None:
            continue
        ends = [(t.start_x_mm, t.start_y_mm), (t.end_x_mm, t.end_y_mm)]
        if t.mid_x_mm is not None and t.mid_y_mm is not None:
            ends.insert(1, (t.mid_x_mm, t.mid_y_mm))
        pts = [frame.pt((_nm(x), _nm(y))) for x, y in ends]
        width = round(_nm(t.width_mm) / 1e6, 4)
        for a, b in pairwise(pts):
            tracks.append(a + b + [width, side, t.net or ""])
    # By reference, a later footprint with the same one in its place, as
    # the SWIG mode read them.
    parts = {fp.ref: _part(fp, frame) for fp in footprints}
    return Layout(
        outline=[[frame.pt(p) for p in ring] for ring in outline],
        holes=[[frame.pt(p) for p in ring] for ring in holes],
        keepouts=keepouts,
        vias=vias,
        parts=parts,
        tracks=tracks,
        clearance=round(_nm(rules.get("min_clearance", 0.0)) / 1e6, 4),
    )
