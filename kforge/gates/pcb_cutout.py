"""PCB-CUTOUT: the board leaves room for a part that sits down into it.

A mid-mount receptacle sits in a notch in the board's edge, and its
drawing dimensions more than the notch. dyad.ink Rev B main's USB-C
(SHOU HAN TYPE-C 16PFS 2JCB0.8-H7.45, C3020051) wants a 10.20 x 4.95
notch with a 0.65 mm half-round relief in each side for the shell's bumps
and a 0.50 mm circle at each inner corner. The board had the plain
rectangle: the outline came from a model, the land from a fact, nothing
compared them, and every fab gate passed a connector that could not have
seated.

A part's body fact can carry its required cut-out, rects and circles
placed from two of its pads (kforge.facts.bodies). This gate puts each
shape where the part is placed and fails when any board is left inside
it: an Edge.Cuts line crosses it, or it lies on the board entirely. A
notch larger than the cut-out passes; how loose it is is the designer's
call. The test is on the outline alone, so no 3D model is needed.
"""

from __future__ import annotations

import math

from kforge.facts.bodies import BodyFact, CutoutShape, load_bodies
from kforge.gates.base import UNCHECKED_KEY, Context, Finding, finish, na, unchecked
from kforge.model import Part
from kforge.model.courtyard import EdgeIndex, Segment
from kforge.model.vias import absolute_point, has_copper

# How far into a shape an edge may stand and still count as its boundary:
# float noise, and an outline drawn exactly on the cut-out.
TOLERANCE_MM = 0.01

Point = tuple[float, float]


# How far the placed land's frame pads may differ from the land the
# cut-out was measured on: float noise, not a trimmed pad.
LAND_TOLERANCE_MM = 0.01


def _frame(part: Part, fact: BodyFact) -> tuple[Point, Point, Point] | str:
    """The origin and the u and v unit vectors of the fact's pad frame, in
    the footprint's own coordinates, or why they cannot be found: a pad
    missing, or the land drawn differently from the one the cut-out was
    measured on."""
    assert fact.cutout_frame is not None and fact.cutout_pads_mm is not None
    pads = []
    for number in fact.cutout_frame:
        lands = [l for l in part.lands if l.number == number and has_copper(l)]
        if len(lands) != 1:
            return (
                f"its footprint has {len(lands) or 'no'} pad(s) numbered "
                f"{number!r}, and the cut-out is placed from exactly one"
            )
        pads.append(lands[0])
    (x1, y1), (x2, y2) = ((l.x_mm, l.y_mm) for l in pads)
    length = math.hypot(x2 - x1, y2 - y1)
    if length == 0:
        return (
            f"pads {fact.cutout_frame[0]} and {fact.cutout_frame[1]} lie on each other"
        )
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    sizes = [_along(part, land, ux, uy) for land in pads]
    off = max(
        abs(length - fact.cutout_span_mm),
        *(
            abs(got - want)
            for size, sized in zip(sizes, fact.cutout_pads_mm, strict=True)
            for got, want in zip(size, sized, strict=True)
        ),
    )
    drawn = [f"{length:.3f} mm apart"] + [
        f"{land.number} {a:.3f} x {b:.3f} mm"
        for land, (a, b) in zip(pads, sizes, strict=True)
    ]
    measured = [f"{fact.cutout_span_mm:.3f} mm apart"] + [
        f"{n} {a:.3f} x {b:.3f} mm"
        for n, (a, b) in zip(fact.cutout_frame, fact.cutout_pads_mm, strict=True)
    ]
    if off > LAND_TOLERANCE_MM:
        return (
            f"its frame pads are drawn differently ({', '.join(drawn)}) from the "
            f"land the cut-out was measured on ({', '.join(measured)}), so where "
            "the cut-out falls on this land is not known. Measure it on this land "
            "and give the board its own body fact in kforge.facts/bodies"
        )
    # A back-side footprint is stored mirrored, so v turns the other way.
    vx, vy = (-uy, ux) if part.side != "B" else (uy, -ux)
    return ((x1 + x2) / 2, (y1 + y2) / 2), (ux, uy), (vx, vy)


def _along(part: Part, land, ux: float, uy: float) -> tuple[float, float]:
    """A pad's size along the frame's u and v, for a frame square to the
    footprint's axes."""
    own = (land.rotation_deg - (part.rotation_deg or 0.0)) % 180
    w, h = land.size_x_mm, land.size_y_mm
    if abs(own - 90) < 1:
        w, h = h, w
    return (w, h) if abs(ux) >= abs(uy) else (h, w)


def _place(part: Part, frame, u: float, v: float) -> Point:
    (ox, oy), (ux, uy), (vx, vy) = frame
    return absolute_point(part, ox + u * ux + v * vx, oy + u * uy + v * vy)


def _cross(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _inside_convex(p: Point, ring: list[Point]) -> bool:
    signs = [_cross(a, b, p) for a, b in zip(ring, ring[1:] + ring[:1], strict=True)]
    return all(s > 0 for s in signs) or all(s < 0 for s in signs)


def _segments_cross(a: Point, b: Point, c: Point, d: Point) -> bool:
    d1, d2 = _cross(c, d, a), _cross(c, d, b)
    d3, d4 = _cross(a, b, c), _cross(a, b, d)
    return d1 * d2 < 0 and d3 * d4 < 0


def _distance(p: Point, a: Point, b: Point) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    n = dx * dx + dy * dy
    t = (
        0.0
        if n == 0
        else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / n))
    )
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _on_board(p: Point, segments: list[Segment]) -> bool:
    """Even-odd: a ray to the right crosses the outline an odd number of
    times. Holes in the board are lines of the outline too."""
    x, y = p
    inside = False
    for x1, y1, x2, y2 in segments:
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _board_in(
    part: Part, frame, shape: CutoutShape, segments: list[Segment]
) -> str | None:
    """How board is left in the shape, or None when it is clear."""
    centre = _place(part, frame, shape.u_mm, shape.v_mm)
    if shape.kind == "circle":
        r = shape.size_u_mm / 2 - TOLERANCE_MM
        crossed = any(
            _distance(centre, (s[0], s[1]), (s[2], s[3])) < r for s in segments
        )
    else:
        hu = shape.size_u_mm / 2 - TOLERANCE_MM
        hv = shape.size_v_mm / 2 - TOLERANCE_MM
        ring = [
            _place(part, frame, shape.u_mm + su * hu, shape.v_mm + sv * hv)
            for su, sv in ((-1, -1), (1, -1), (1, 1), (-1, 1))
        ]
        edges = list(zip(ring, ring[1:] + ring[:1], strict=True))
        crossed = any(
            _inside_convex((s[0], s[1]), ring)
            or _inside_convex((s[2], s[3]), ring)
            or any(_segments_cross((s[0], s[1]), (s[2], s[3]), a, b) for a, b in edges)
            for s in segments
        )
    if crossed:
        return "the board's edge runs through it"
    if _on_board(centre, segments):
        return "it lies on the board, not cut out"
    return None


def _size(shape: CutoutShape) -> str:
    if shape.kind == "circle":
        return f"{shape.size_u_mm:g} mm circle"
    return f"{shape.size_u_mm:g} x {shape.size_v_mm:g} mm"


class PcbCutout:
    id = "PCB-CUTOUT"
    what = (
        "the board is cut away wherever a part's drawing needs it cut, reliefs included"
    )
    stages = frozenset({"layout", "fab"})
    origin = (
        "dyad.ink Rev B main's mid-mount USB-C notch left out the drawing's "
        "side and corner reliefs, and every fab gate passed it (2026-12-29)"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        design = ctx.load_pcb()
        facts = load_bodies(ctx.repo)
        findings: list[Finding] = []
        placed: list[tuple[Part, BodyFact]] = []
        for part in sorted(design.parts.values(), key=lambda p: p.ref):
            if part.dnp or not part.lands:
                continue
            found = facts.find(part)
            if found.status == "conflict":
                findings.append(
                    Finding(
                        key=f"{UNCHECKED_KEY}:{part.ref}",
                        detail=(
                            f"{part.ref}: {found.detail}. Its board cut-out was "
                            "not checked"
                        ),
                    )
                )
                continue
            fact = found.fact
            if fact is None or not fact.cutout:
                continue
            if found.doubt:
                findings.append(
                    Finding(
                        key=f"identity:{part.ref}",
                        detail=(
                            f"{part.ref}: {found.doubt}. It was checked against "
                            f"the fact for {fact.ident.label}"
                        ),
                    )
                )
            placed.append((part, fact))
        if not placed and not findings:
            return na(self, "no part whose body fact asks for a board cut-out")
        segments = EdgeIndex(design).segments
        if placed and not segments:
            return unchecked(
                self,
                f"the board has no Edge.Cuts outline, so the cut-out of "
                f"{', '.join(p.ref for p, _ in placed)} cannot be compared with it",
            )
        shapes = 0
        sources: list[str] = []
        for part, fact in placed:
            frame = _frame(part, fact)
            if isinstance(frame, str):
                findings.append(
                    Finding(
                        key=f"{UNCHECKED_KEY}:{part.ref}:cutout",
                        detail=(
                            f"{part.ref} ({fact.ident.label}): {frame}. Its board "
                            "cut-out was not checked"
                        ),
                    )
                )
                continue
            for i, shape in enumerate(fact.cutout, start=1):
                shapes += 1
                why = _board_in(part, frame, shape, segments)
                if why is None:
                    continue
                at = _place(part, frame, shape.u_mm, shape.v_mm)
                drawing = f"{part.ref}'s cut-out: {fact.source}"
                if drawing not in sources:
                    sources.append(drawing)
                findings.append(
                    Finding(
                        key=f"{part.ref}:cutout{i}",
                        detail=(
                            f"{part.ref} ({fact.ident.label}) needs the board cut "
                            f"away for its {shape.what}, {_size(shape)}, and {why}. "
                            "Cut Edge.Cuts to the drawing"
                        ),
                        at=(at,),
                    )
                )
        return finish(
            self,
            ctx,
            findings,
            f"{shapes} cut-out shape(s) of {len(placed)} part(s) compared with "
            "Edge.Cuts",
            notes=sources,
        )
