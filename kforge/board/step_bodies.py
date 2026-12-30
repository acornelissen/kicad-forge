"""Where each part's body sits in a board STEP that KiCad exported.

KiCad writes the board as an assembly: one occurrence for each part, named
by its reference designator, placed by a transform, and often holding the
model's own sub-assemblies with transforms of their own. This reads only
what a box needs. For every solid it takes the vertices, the furthest
points of the circle and ellipse arcs between them, the control points of
spline curves and surfaces, the box round each whole sphere, square to its
own axis, and the patch of each torus that its face's edges enclose, or
the whole torus where they do not plainly enclose one. Then it
follows the transforms up to the board. A box measured this way can come
out larger than the body only where a spline, a sphere or a whole torus
bulges less than its hull, never smaller.

The file is untrusted input: a model can come from anywhere. Nothing in
it is evaluated, references are followed with a visited set, and anything
this reader cannot follow raises ForgeError rather than measuring wrong.
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass

from kforge import ForgeError

# One record of the DATA section: "#12 = TYPE(...);" or a complex entity
# "#12 = ( TYPE_A(...) TYPE_B(...) );". Strings may hold ';', so the body
# is matched string-aware.
_RECORD = re.compile(r"#(\d+)\s*=\s*((?:'(?:[^']|'')*'|[^;'])*);")
_TOKEN = re.compile(
    r"\s*(?:(#\d+)|('(?:[^']|'')*')|([A-Z_][A-Z0-9_]*)\s*(?=\()|"
    r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)|(\.[A-Z_]+\.)|([(),$*]))"
)

_TYPE = re.compile(r"([A-Z_][A-Z0-9_]*)\s*\(")

_SOLIDS = (
    "MANIFOLD_SOLID_BREP",
    "BREP_WITH_VOIDS",
    "FACETED_BREP",
    "SHELL_BASED_SURFACE_MODEL",
)
_MAX_DEPTH = 64  # assembly levels; a real board has three or four
_MAX_INSTANCES = 200_000


class _Ref(int):
    """A reference to another record, as opposed to a number."""


@dataclass(frozen=True)
class Box:
    lo: tuple[float, float, float]
    hi: tuple[float, float, float]

    def union(self, other: Box) -> Box:
        (x0, y0, z0), (x1, y1, z1) = self.lo, self.hi
        (u0, v0, w0), (u1, v1, w1) = other.lo, other.hi
        return Box(
            (min(x0, u0), min(y0, v0), min(z0, w0)),
            (max(x1, u1), max(y1, v1), max(z1, w1)),
        )


def _parse_args(text: str, where: str):
    """A record's body as nested lists: [(TYPE, args), ...] for each entity
    in it (one, or several for a complex entity)."""
    out: list = []
    stack: list[list] = [out]
    pending_type: str | None = None
    pos = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            if text[pos:].strip() == "":
                break
            raise ForgeError(f"STEP record {where} could not be read")
        pos = m.end()
        ref, string, name, number, enum, punct = m.groups()
        if ref:
            stack[-1].append(_Ref(ref[1:]))
        elif string is not None:
            stack[-1].append(string[1:-1].replace("''", "'"))
        elif name:
            pending_type = name
        elif number:
            stack[-1].append(float(number))
        elif enum:
            stack[-1].append(enum)
        elif punct == "(":
            new: list = []
            if pending_type is not None:
                stack[-1].append((pending_type, new))
                pending_type = None
            else:
                stack[-1].append(new)
            stack.append(new)
            if len(stack) > 256:
                raise ForgeError(f"STEP record {where} nests too deep")
        elif punct == ")":
            if len(stack) == 1:
                raise ForgeError(f"STEP record {where} has an unbalanced ')'")
            stack.pop()
        elif punct in "$*":
            stack[-1].append(None)
    if len(stack) != 1:
        raise ForgeError(f"STEP record {where} has an unbalanced '('")
    # A simple entity is [(TYPE, args)]; a complex one [[(A, ..), (B, ..)]].
    if len(out) == 1 and isinstance(out[0], list):
        return [e for e in out[0] if isinstance(e, tuple)]
    return [e for e in out if isinstance(e, tuple)]


class _Step:
    def __init__(self, text: str):
        start = text.find("DATA;")
        if start < 0:
            raise ForgeError("not a STEP file: no DATA section")
        self.raw: dict[int, str] = {}
        for m in _RECORD.finditer(text, start):
            self.raw[int(m.group(1))] = m.group(2)
        self._parsed: dict[int, list] = {}
        self.by_type: dict[str, list[int]] = {}
        for n, body in self.raw.items():
            for t in _TYPE.findall(body):
                self.by_type.setdefault(t, []).append(n)
        for ids in self.by_type.values():
            ids[:] = sorted(set(ids))

    def get(self, n: int) -> dict[str, list]:
        """Record n as {TYPE: args} for each entity in it."""
        if n not in self._parsed:
            body = self.raw.get(n)
            if body is None:
                raise ForgeError(f"STEP file refers to #{n}, which it does not hold")
            self._parsed[n] = _parse_args(body, f"#{n}")
        return dict(self._parsed[n])

    def has(self, n: int, t: str) -> bool:
        return t in self.get(n)

    def kind(self, n: int) -> str:
        return next(iter(self.get(n)))

    def point(self, n: int) -> tuple[float, float, float]:
        args = self.get(n).get("CARTESIAN_POINT")
        if args is None:
            raise ForgeError(f"STEP #{n} should be a point")
        xyz = [float(v) for v in args[1]] + [0.0] * (3 - len(args[1]))
        return (xyz[0], xyz[1], xyz[2])

    def direction(self, n: int) -> tuple[float, float, float]:
        args = self.get(n).get("DIRECTION")
        if args is None:
            raise ForgeError(f"STEP #{n} should be a direction")
        v = [float(x) for x in args[1]] + [0.0] * (3 - len(args[1]))
        length = math.sqrt(sum(c * c for c in v))
        if length == 0:
            raise ForgeError(f"STEP #{n} is a direction of zero length")
        return (v[0] / length, v[1] / length, v[2] / length)

    def frame(self, n: int):
        """AXIS2_PLACEMENT_3D n as (origin, x, y, z)."""
        args = self.get(n).get("AXIS2_PLACEMENT_3D")
        if args is None:
            raise ForgeError(f"STEP #{n} should be a placement")
        o = self.point(args[1])
        z = self.direction(args[2]) if args[2] is not None else (0.0, 0.0, 1.0)
        x = self.direction(args[3]) if args[3] is not None else _any_normal(z)
        # Make x square to z, as the standard does, then y = z cross x.
        d = sum(a * b for a, b in zip(x, z))
        x = _unit(tuple(a - d * b for a, b in zip(x, z)))
        y = _cross(z, x)
        return o, x, y, z


def _unit(v):
    length = math.sqrt(sum(c * c for c in v))
    if length == 0:
        raise ForgeError("STEP placement has parallel axes")
    return tuple(c / length for c in v)


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _any_normal(z):
    a = (1.0, 0.0, 0.0) if abs(z[0]) < 0.9 else (0.0, 1.0, 0.0)
    return _unit(_cross(_cross(z, a), z))


# A transform is (R, t): a 3x3 rotation as rows and a translation.
_IDENTITY = (((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)), (0.0, 0.0, 0.0))


def _from_frame(frame):
    o, x, y, z = frame
    rows = tuple((x[i], y[i], z[i]) for i in range(3))
    return rows, o


def _inverse(tr):
    r, t = tr
    rt = tuple(tuple(r[j][i] for j in range(3)) for i in range(3))
    return rt, tuple(-sum(rt[i][j] * t[j] for j in range(3)) for i in range(3))


def _compose(a, b):
    """a after b."""
    ra, ta = a
    rb, tb = b
    r = tuple(
        tuple(sum(ra[i][k] * rb[k][j] for k in range(3)) for j in range(3))
        for i in range(3)
    )
    t = tuple(sum(ra[i][k] * tb[k] for k in range(3)) + ta[i] for i in range(3))
    return r, t


def _apply(tr, p):
    r, t = tr
    return tuple(sum(r[i][k] * p[k] for k in range(3)) + t[i] for i in range(3))


def _length_scale(step: _Step) -> float:
    """Millimetres per length unit of the file."""
    for n in step.by_type.get("LENGTH_UNIT", []):
        e = step.get(n)
        if "SI_UNIT" in e:
            prefix, name = e["SI_UNIT"][0], e["SI_UNIT"][1]
            if name != ".METRE.":
                continue
            return {".MILLI.": 1.0, ".CENTI.": 10.0, None: 1000.0}.get(
                prefix, 0.0
            ) or _bad_unit()
        if "CONVERSION_BASED_UNIT" in e:
            label = str(e["CONVERSION_BASED_UNIT"][0]).upper()
            if label in ("INCH", "IN"):
                return 25.4
            _bad_unit()
    return 1.0


def _bad_unit():
    raise ForgeError("STEP file uses a length unit kforge does not read")


class _Points:
    """The points that bound one representation's solids, in its own frame."""

    def __init__(self, step: _Step):
        self.step = step
        self.cache: dict[int, list] = {}

    def of_rep(self, rep: int) -> list:
        if rep in self.cache:
            return self.cache[rep]
        e = self.step.get(rep)
        kind = next(iter(e))
        items = e[kind][1]
        pts: list = []
        for item in items:
            if isinstance(item, _Ref) and any(self.step.has(item, s) for s in _SOLIDS):
                pts.extend(self._solid(item))
        self.cache[rep] = pts
        return pts

    def _solid(self, root: int) -> list:
        step = self.step
        pts: list = []
        seen: set[int] = set()
        todo = [root]
        while todo:
            n = todo.pop()
            if n in seen:
                continue
            seen.add(n)
            e = step.get(n)
            if "VERTEX_POINT" in e:
                pts.append(step.point(e["VERTEX_POINT"][1]))
                continue
            if "EDGE_CURVE" in e:
                pts.extend(self._edge(e["EDGE_CURVE"]))
                todo.extend([e["EDGE_CURVE"][1], e["EDGE_CURVE"][2]])
                continue
            if "ADVANCED_FACE" in e:
                patch = self._torus_patch(e["ADVANCED_FACE"])
                if patch is not None:
                    pts.extend(patch)
                    # Its edges still count; its surface no longer does.
                    todo.extend(_refs(e["ADVANCED_FACE"][1]))
                    continue
            if "SPHERICAL_SURFACE" in e or "TOROIDAL_SURFACE" in e:
                kind = (
                    "SPHERICAL_SURFACE"
                    if "SPHERICAL_SURFACE" in e
                    else "TOROIDAL_SURFACE"
                )
                args = e[kind]
                o, x, y, z = step.frame(args[1])
                if kind == "TOROIDAL_SURFACE":
                    # Out to major + minor radius round its axis, but only
                    # the minor radius along it.
                    radial, axial = float(args[2]) + float(args[3]), float(args[3])
                else:
                    radial = axial = float(args[2])
                pts.extend(
                    tuple(o[i] + a * x[i] + b * y[i] + c * z[i] for i in range(3))
                    for a in (-radial, radial)
                    for b in (-radial, radial)
                    for c in (-axial, axial)
                )
                continue
            if any(k.startswith("B_SPLINE_SURFACE") for k in e):
                pts.extend(self._controls(e))
                continue
            if "CARTESIAN_POINT" in e or "DIRECTION" in e or "AXIS2_PLACEMENT_3D" in e:
                continue
            for args in e.values():
                todo.extend(_refs(args))
        return pts

    def _torus_patch(self, face) -> list | None:
        """Points that bound a toroidal face, or None when its edges do not
        plainly enclose a patch of its torus (one that runs right round it,
        a curve this does not trace, edges that do not close): the whole
        torus bounds it then.

        The edges are traced in the torus's own two angles. A loop that
        closes there without going round encloses the face when the face
        lies on its left, which the file's orientation flags say: a rounded
        corner's four edges also bound all the rest of its torus."""
        step = self.step
        surface = step.get(face[2]).get("TOROIDAL_SURFACE")
        if surface is None:
            return None
        o, x, y, z = step.frame(surface[1])
        major, minor = float(surface[2]), float(surface[3])
        if not 0 < minor < major:
            return None
        for bound in _refs(face[1]):
            e = step.get(bound)
            args = e.get("FACE_OUTER_BOUND") or e.get("FACE_BOUND")
            points = self._loop(args[1]) if args else None
            if args is None or points is None:
                return None
            uv = _torus_angles(points, o, x, y, z, major)
            if uv is None:
                return None
            area = sum(a[0] * b[1] - b[0] * a[1] for a, b in itertools.pairwise(uv))
            if (args[2] == ".F.") != (face[3] == ".F."):
                area = -area
            if area > 1e-9:
                return _torus_points(uv, o, x, y, z, major, minor)
        return None

    def _loop(self, n: int) -> list | None:
        """An edge loop as a closed line of points, or None."""
        loop = self.step.get(n).get("EDGE_LOOP")
        if loop is None:
            return None
        out: list = []
        for ref in _refs(loop[1])[::-1]:
            edge = self.step.get(ref).get("ORIENTED_EDGE")
            curve = self.step.get(edge[3]).get("EDGE_CURVE") if edge else None
            traced = self._trace(curve) if edge and curve else None
            if edge is None or traced is None:
                return None
            if edge[4] == ".F.":
                traced = traced[::-1]
            if out and math.dist(out[-1], traced[0]) > _JOIN:
                return None
            out += traced
        return out if out and math.dist(out[-1], out[0]) <= _JOIN else None

    def _trace(self, args) -> list | None:
        """Points along an edge from its start to its end, or None for a
        curve this does not trace."""
        step = self.step
        a = step.point(step.get(args[1])["VERTEX_POINT"][1])
        b = step.point(step.get(args[2])["VERTEX_POINT"][1])
        curve = self._curve(args[3])
        same = args[4] != ".F."
        if "CIRCLE" in curve:
            o, x, y, _ = step.frame(curve["CIRCLE"][1])
            r = float(curve["CIRCLE"][2])
            t1, t2 = _angle(o, x, y, r, r, a), _angle(o, x, y, r, r, b)
            turn = 2 * math.pi
            if args[1] == args[2]:
                span = turn if same else -turn
            else:
                span = (t2 - t1) % turn if same else -((t1 - t2) % turn)
            n = max(2, math.ceil(abs(span) / _STEP))
            out = []
            for i in range(n + 1):
                t = t1 + span * i / n
                out.append(
                    tuple(
                        o[k] + r * (math.cos(t) * x[k] + math.sin(t) * y[k])
                        for k in range(3)
                    )
                )
            return out
        spline = _spline(step, curve)
        if spline is None:
            return None
        out = _spline_points(*spline)
        if not same:
            out = out[::-1]
        if math.dist(out[0], a) > _JOIN or math.dist(out[-1], b) > _JOIN:
            return None  # an edge that uses part of its curve
        return out

    def _controls(self, e: dict) -> list:
        out = []
        for k, args in e.items():
            if k.startswith("B_SPLINE"):
                for r in _refs(args):
                    if self.step.has(r, "CARTESIAN_POINT"):
                        out.append(self.step.point(r))
        return out

    def _curve(self, n: int) -> dict:
        """The 3D curve under a surface or seam curve wrapper."""
        for _ in range(8):
            e = self.step.get(n)
            for wrap in ("SURFACE_CURVE", "SEAM_CURVE", "INTERSECTION_CURVE"):
                if wrap in e:
                    n = e[wrap][1]
                    break
            else:
                if "TRIMMED_CURVE" in e:
                    n = e["TRIMMED_CURVE"][1]
                    continue
                return e
        return self.step.get(n)

    def _edge(self, args) -> list:
        step = self.step
        a = step.point(step.get(args[1])["VERTEX_POINT"][1])
        b = step.point(step.get(args[2])["VERTEX_POINT"][1])
        curve = self._curve(args[3])
        same = args[4] != ".F."
        if any(k.startswith("B_SPLINE_CURVE") for k in curve):
            return self._controls(curve)
        if "CIRCLE" in curve or "ELLIPSE" in curve:
            kind = "CIRCLE" if "CIRCLE" in curve else "ELLIPSE"
            c = curve[kind]
            o, x, y, _ = step.frame(c[1])
            r1 = float(c[2])
            r2 = float(c[3]) if kind == "ELLIPSE" else r1
            return _arc_extremes(o, x, y, r1, r2, a, b, same, args[1] == args[2])
        return []


# How far apart two edges' ends may be and still meet, in the file's units.
_JOIN = 1e-3
_MAX_DEGREE = 25  # OpenCASCADE's own limit for a spline
# The angle between points traced on an arc and across a torus.
_STEP = math.pi / 24


def _spline(step: _Step, curve: dict):
    """A B-spline curve's (degree, control points, knots, weights), knots
    repeated by their multiplicity, or None when the record is not one."""
    knots = curve.get("B_SPLINE_CURVE_WITH_KNOTS")
    if knots is None:
        return None
    base = curve.get("B_SPLINE_CURVE")
    head = base if base is not None else knots[1:]
    tail = knots if base is not None else knots[6:]
    points = [step.point(r) for r in head[1]]
    degree = int(head[0])
    # Checked before the knots are written out: a count in a file kforge did
    # not write could ask for any number of them.
    if not 1 <= degree <= _MAX_DEGREE or len(tail[0]) != len(tail[1]):
        return None
    if any(not 1 <= m <= degree + 1 for m in tail[0]):
        return None
    vector = [float(k) for m, k in zip(tail[0], tail[1]) for _ in range(int(m))]
    rational = curve.get("RATIONAL_B_SPLINE_CURVE")
    weights = [float(w) for w in rational[0]] if rational else [1.0] * len(points)
    if len(vector) != len(points) + degree + 1 or len(weights) != len(points):
        return None
    if min(weights) <= 0 or any(a > b for a, b in itertools.pairwise(vector)):
        return None
    return degree, points, vector, weights


def _spline_points(degree, points, knots, weights, per_span: int = 8) -> list:
    """Points along a B-spline (de Boor), `per_span` to each knot span."""
    held = [(*(c * w for c in p), w) for p, w in zip(points, weights)]
    out = []
    for i in range(degree, len(points)):
        lo, hi = knots[i], knots[i + 1]
        if hi <= lo:
            continue
        for j in range(per_span + 1):
            if j == 0 and out:
                continue
            t = lo + (hi - lo) * j / per_span
            d = held[i - degree : i + 1]
            for r in range(1, degree + 1):
                for k in range(degree, r - 1, -1):
                    left = knots[i - degree + k]
                    f = (t - left) / (knots[i + 1 + k - r] - left)
                    d[k] = tuple((1 - f) * p + f * q for p, q in zip(d[k - 1], d[k]))
            x, y, z, w = d[degree]
            out.append((x / w, y / w, z / w))
    return out


def _torus_angles(points, o, x, y, z, major) -> list | None:
    """A closed line of points on a torus as its two angles, each following
    on from the last, or None when the line goes round the torus."""
    out: list[tuple[float, float]] = []
    for p in points:
        d = tuple(a - b for a, b in zip(p, o))
        dx, dy, dz = (sum(a * b for a, b in zip(d, axis)) for axis in (x, y, z))
        u, v = math.atan2(dy, dx), math.atan2(dz, math.hypot(dx, dy) - major)
        if out:
            u += 2 * math.pi * round((out[-1][0] - u) / (2 * math.pi))
            v += 2 * math.pi * round((out[-1][1] - v) / (2 * math.pi))
        out.append((u, v))
    if any(abs(a - b) > 1.0 for a, b in zip(out[0], out[-1])):
        return None
    return [*out, out[0]]


def _torus_points(uv, o, x, y, z, major, minor) -> list:
    """Points whose hull holds the patch of the torus between the least and
    greatest of each angle in `uv`, a few micrometres to spare: each is
    moved out along the axes by as much as the surface can bulge between
    them, and no further than the whole torus reaches."""
    reach = (major + minor, major + minor, minor)
    ranges = []
    for k in (0, 1):
        lo, hi = min(p[k] for p in uv), max(p[k] for p in uv)
        n = max(1, math.ceil((hi - lo) / _STEP))
        ranges.append([lo + (hi - lo) * i / n for i in range(n + 1)])
    slack = (major + 2 * minor) * (1 - math.cos(_STEP / 2))
    out = []
    for u in ranges[0]:
        for v in ranges[1]:
            rho = major + minor * math.cos(v)
            at = (rho * math.cos(u), rho * math.sin(u), minor * math.sin(v))
            for corner in itertools.product((-slack, slack), repeat=3):
                a, b, c = (
                    max(-most, min(most, p + q))
                    for p, q, most in zip(at, corner, reach)
                )
                out.append(
                    tuple(o[i] + a * x[i] + b * y[i] + c * z[i] for i in range(3))
                )
    return out


def _refs(args) -> list[int]:
    out = []
    stack = [args]
    while stack:
        v = stack.pop()
        if isinstance(v, _Ref):
            out.append(int(v))
        elif isinstance(v, list):
            stack.extend(v)
        elif isinstance(v, tuple):
            stack.append(v[1])
    return out


def _angle(o, x, y, r1, r2, p) -> float:
    d = tuple(pi - oi for pi, oi in zip(p, o))
    return math.atan2(
        sum(a * b for a, b in zip(d, y)) / r2, sum(a * b for a, b in zip(d, x)) / r1
    )


def _arc_extremes(o, x, y, r1, r2, a, b, same, closed) -> list:
    """The points of an arc from a to b that are furthest along each axis."""
    if closed:
        start, span = 0.0, 2 * math.pi
    else:
        t1, t2 = _angle(o, x, y, r1, r2, a), _angle(o, x, y, r1, r2, b)
        if not same:
            t1, t2 = t2, t1
        start, span = t1, (t2 - t1) % (2 * math.pi) or 2 * math.pi
    out = []
    for k in range(3):
        phi = math.atan2(r2 * y[k], r1 * x[k])
        for t in (phi, phi + math.pi):
            if (t - start) % (2 * math.pi) <= span + 1e-9:
                out.append(
                    tuple(
                        o[i] + r1 * math.cos(t) * x[i] + r2 * math.sin(t) * y[i]
                        for i in range(3)
                    )
                )
    return out


def _links(step: _Step):
    """Representation links: same-frame pairs, and (child, parent,
    transform, relationship id) for placed ones."""
    same: list[tuple[int, int]] = []
    placed: list[tuple[int, int, tuple, int]] = []
    kinds = ("REPRESENTATION_RELATIONSHIP", "SHAPE_REPRESENTATION_RELATIONSHIP")
    ids = sorted({n for k in kinds for n in step.by_type.get(k, [])})
    for n in ids:
        e = step.get(n)
        rel = e.get("REPRESENTATION_RELATIONSHIP") or e.get(
            "SHAPE_REPRESENTATION_RELATIONSHIP"
        )
        if rel is None:
            continue
        rep1, rep2 = rel[2], rel[3]
        if "REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION" in e:
            op = e["REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION"][0]
            t = step.get(op).get("ITEM_DEFINED_TRANSFORMATION")
            if t is None:
                raise ForgeError(
                    f"STEP #{n} places a part by a transform kforge does not read"
                )
            a1 = _from_frame(step.frame(t[2]))
            a2 = _from_frame(step.frame(t[3]))
            # The child's points, given relative to its own frame a1, are
            # placed at a2 in the parent.
            placed.append((rep1, rep2, _compose(a2, _inverse(a1)), n))
        else:
            same.append((rep1, rep2))
    if step.by_type.get("MAPPED_ITEM"):
        raise ForgeError(
            "STEP file places shapes by mapped items, which kforge does not read"
        )
    return same, placed


def _occurrence_names(step: _Step) -> dict[int, str]:
    """Placed relationship id -> the name of the occurrence it places."""
    out: dict[int, str] = {}
    for n in step.by_type.get("CONTEXT_DEPENDENT_SHAPE_REPRESENTATION", []):
        cdsr = step.get(n).get("CONTEXT_DEPENDENT_SHAPE_REPRESENTATION")
        if cdsr is None:
            continue
        pds = step.get(cdsr[1]).get("PRODUCT_DEFINITION_SHAPE")
        if pds is None:
            continue
        nauo = step.get(pds[2]).get("NEXT_ASSEMBLY_USAGE_OCCURRENCE")
        if nauo is not None:
            out[int(cdsr[0])] = str(nauo[1])
    return out


@dataclass(frozen=True)
class Body:
    box: Box
    # Where the occurrence's own origin was placed, in z: for a part, the
    # face it is mounted on plus its model's z offset (less it, on the back).
    placed_z: tuple[float, ...]


def bodies(text: str) -> dict[str, Body]:
    """The box, in the board's frame and millimetres, around everything
    under each top-level occurrence of a board STEP, by occurrence name.
    KiCad names a part's occurrence by its reference designator."""
    step = _Step(text)
    scale = _length_scale(step)
    same, placed = _links(step)
    names = _occurrence_names(step)

    # Reps joined without a transform share a frame: group them.
    group: dict[int, int] = {}

    def find(n: int) -> int:
        while group.get(n, n) != n:
            group[n] = group.get(group[n], group[n])
            n = group[n]
        return n

    for a, b in same:
        ra, rb = find(a), find(b)
        if ra != rb:
            group[ra] = rb
    members: dict[int, list[int]] = {}
    reps = {r for pair in same for r in pair} | {
        r for c, p, _, _ in placed for r in (c, p)
    }
    for r in reps:
        members.setdefault(find(r), []).append(r)

    children: dict[int, list] = {}
    has_parent: set[int] = set()
    for c, p, tr, rel in placed:
        children.setdefault(find(p), []).append((find(c), tr, rel))
        has_parent.add(find(c))
    roots = [g for g in members if g not in has_parent]
    if not roots:
        raise ForgeError("STEP file's assembly has no top")

    points = _Points(step)
    out: dict[str, Box] = {}
    placed_z: dict[str, list[float]] = {}
    count = 0
    # Walk down from each top: (group, transform to the board, the name of
    # the top-level occurrence it is under, depth).
    todo = [(g, _IDENTITY, None, 0) for g in roots]
    while todo:
        g, tr, name, depth = todo.pop()
        count += 1
        if depth > _MAX_DEPTH or count > _MAX_INSTANCES:
            raise ForgeError("STEP assembly is nested too deep or too often to measure")
        if name is not None:
            for rep in members[g]:
                for p in points.of_rep(rep):
                    q = tuple(c * scale for c in _apply(tr, p))
                    box = Box(q, q)
                    out[name] = out[name].union(box) if name in out else box
        for child, ctr, rel in children.get(g, []):
            under = name if name is not None else names.get(rel, f"#{rel}")
            placed = _compose(tr, ctr)
            if name is None:
                placed_z.setdefault(under, []).append(placed[1][2] * scale)
            todo.append((child, placed, under, depth + 1))
    return {name: Body(box, tuple(placed_z.get(name, ()))) for name, box in out.items()}
