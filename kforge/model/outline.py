"""Distance from a point to the board edge, against Edge.Cuts as drawn.

kforge.model.BoardOutline is a bounding box, and for its own job - "is this
footprint on the board at all" - that is the right amount of precision. For
"how far is this pad from the edge" it is not merely imprecise, it can be
measuring a different board: the ICARUS coupon is an 81x81 panel holding four
17mm circular boards, where a part 1.57mm from its own rim reads as 25mm from
the panel's bounding box.

So this walks the real primitives. Arcs stay arcs rather than being flattened
into polylines: the coupon's outline is 38 lines and 32 arcs, and keeping the
32 analytic is both exact and two orders of magnitude cheaper than the ~1000
segments a 0.02mm-chord flattening would need.

Every Edge.Cuts drawing is a board edge, including internal cutouts and the
routed slots between panel boards, so the nearest one is the answer whatever
shape the board is. Inside-versus-outside is deliberately not decided here -
that is PCB-OUTLINE's containment question, and a proximity check does not
need it.
"""

from __future__ import annotations

import math

from kforge.model import Design, EdgeArc, EdgeSegment

_TWO_PI = 2 * math.pi


def _closest_on_segment(x: float, y: float, s: EdgeSegment) -> tuple[float, float]:
    dx, dy = s.x2_mm - s.x1_mm, s.y2_mm - s.y1_mm
    if dx == 0.0 and dy == 0.0:
        return s.x1_mm, s.y1_mm
    t = ((x - s.x1_mm) * dx + (y - s.y1_mm) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return s.x1_mm + t * dx, s.y1_mm + t * dy


def _on_circle(a: EdgeArc, angle: float) -> tuple[float, float]:
    return a.cx_mm + a.r_mm * math.cos(angle), a.cy_mm + a.r_mm * math.sin(angle)


def _within_sweep(a: EdgeArc, angle: float) -> bool:
    if a.full:
        return True
    if a.counter_clockwise:
        return (angle - a.start_rad) % _TWO_PI <= (a.end_rad - a.start_rad) % _TWO_PI
    return (a.start_rad - angle) % _TWO_PI <= (a.start_rad - a.end_rad) % _TWO_PI


def _closest_on_arc(x: float, y: float, a: EdgeArc) -> tuple[float, float]:
    if math.isclose(x, a.cx_mm) and math.isclose(y, a.cy_mm):
        return _on_circle(a, a.start_rad)  # dead centre: every point is equal
    angle = math.atan2(y - a.cy_mm, x - a.cx_mm)
    if a.full:
        return _on_circle(a, angle)
    if _within_sweep(a, angle):
        return _on_circle(a, angle)

    # Off the sweep: the nearest point of the arc is one of its ends.
    start, end = _on_circle(a, a.start_rad), _on_circle(a, a.end_rad)
    if math.hypot(x - start[0], y - start[1]) <= math.hypot(x - end[0], y - end[1]):
        return start
    return end


def closest_edge_point(
    design: Design, x_mm: float, y_mm: float
) -> tuple[float, float] | None:
    """The point on the nearest Edge.Cuts drawing, or None when the board has
    no edge geometry. Callers measuring a pad rather than a point want the
    point, not just the distance: a pad is a box, and the gap that matters is
    from the box to the edge, not from its centre."""
    best: tuple[float, float] | None = None
    best_d = float("inf")
    for s in design.edge_segments:
        px, py = _closest_on_segment(x_mm, y_mm, s)
        d = math.hypot(x_mm - px, y_mm - py)
        if d < best_d:
            best, best_d = (px, py), d
    for a in design.edge_arcs:
        px, py = _closest_on_arc(x_mm, y_mm, a)
        d = math.hypot(x_mm - px, y_mm - py)
        if d < best_d:
            best, best_d = (px, py), d
    return best


def distance_to_edge(design: Design, x_mm: float, y_mm: float) -> float | None:
    """Distance from (x, y) to the nearest Edge.Cuts drawing, or None when the
    board has no edge geometry to measure against. Always non-negative: this
    says how close the edge is, not which side of it you are on."""
    p = closest_edge_point(design, x_mm, y_mm)
    return None if p is None else math.hypot(x_mm - p[0], y_mm - p[1])


def _clamp_to_box(
    px: float, py: float, cx: float, cy: float, hw: float, hh: float
) -> tuple[float, float]:
    return min(max(px, cx - hw), cx + hw), min(max(py, cy - hh), cy + hh)


def _point_box_gap(
    px: float, py: float, cx: float, cy: float, hw: float, hh: float
) -> float:
    return math.hypot(max(0.0, abs(px - cx) - hw), max(0.0, abs(py - cy) - hh))


def _cross(ox: float, oy: float, ax: float, ay: float, bx: float, by: float) -> float:
    return (ax - ox) * (by - oy) - (ay - oy) * (bx - ox)


def _seg_seg_gap(
    ax: float,
    ay: float,
    bx: float,
    by: float,
    cx: float,
    cy: float,
    dx: float,
    dy: float,
) -> float:
    """Distance between two segments, zero when they cross."""
    d1 = _cross(ax, ay, bx, by, cx, cy)
    d2 = _cross(ax, ay, bx, by, dx, dy)
    d3 = _cross(cx, cy, dx, dy, ax, ay)
    d4 = _cross(cx, cy, dx, dy, bx, by)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return 0.0
    ab, cd = EdgeSegment(ax, ay, bx, by), EdgeSegment(cx, cy, dx, dy)
    return min(
        _point_seg_distance(cx, cy, ab),
        _point_seg_distance(dx, dy, ab),
        _point_seg_distance(ax, ay, cd),
        _point_seg_distance(bx, by, cd),
    )


def _point_seg_distance(x: float, y: float, s: EdgeSegment) -> float:
    px, py = _closest_on_segment(x, y, s)
    return math.hypot(x - px, y - py)


def _segment_box_gap(
    s: EdgeSegment, cx: float, cy: float, hw: float, hh: float
) -> float:
    """Distance between a segment and an axis-aligned box, zero when the
    segment passes through the box. Testing only the box's corners against the
    segment - the obvious shortcut - misses precisely that case: a board edge
    running straight through a pad measures as the distance to the nearest
    corner instead of the zero it is."""
    x0, x1, y0, y1 = cx - hw, cx + hw, cy - hh, cy + hh
    for px, py in ((s.x1_mm, s.y1_mm), (s.x2_mm, s.y2_mm)):
        if x0 <= px <= x1 and y0 <= py <= y1:
            return 0.0
    edges = (
        (x0, y0, x1, y0),
        (x1, y0, x1, y1),
        (x1, y1, x0, y1),
        (x0, y1, x0, y0),
    )
    return min(_seg_seg_gap(s.x1_mm, s.y1_mm, s.x2_mm, s.y2_mm, *e) for e in edges)


def _straddling_arc_gap(
    a: EdgeArc, cx: float, cy: float, hw: float, hh: float
) -> float:
    """Gap to a box that straddles the arc's circle. It is on the edge only if
    the drawn part of the circle reaches it: a rounded corner is one quarter of
    a circle, and the other three quarters are not board edge.

    Walked rather than solved, in steps of 10 um or less: a corner arc is a few
    millimetres long, so this is cheap, and it needs no case analysis for where
    the circle crosses the box.
    """
    if a.full:
        return 0.0
    if a.counter_clockwise:
        sweep = (a.end_rad - a.start_rad) % _TWO_PI
        sign = 1.0
    else:
        sweep = (a.start_rad - a.end_rad) % _TWO_PI
        sign = -1.0
    steps = max(1, math.ceil(sweep * a.r_mm / 0.01))
    best = math.inf
    for i in range(steps + 1):
        x, y = _on_circle(a, a.start_rad + sign * sweep * i / steps)
        gap = _point_box_gap(x, y, cx, cy, hw, hh)
        if gap == 0.0:
            return 0.0
        best = min(best, gap)
    return best


def _arc_box_gap(a: EdgeArc, cx: float, cy: float, hw: float, hh: float) -> float:
    """Distance between an arc and an axis-aligned box.

    Which end of the box governs depends on which side of the circle it is on,
    and getting that backwards is silent: a pad INSIDE a circular board (the
    normal case on a panel of round boards) is nearest the rim at its corner
    FARTHEST from the centre, while a pad outside is nearest at the corner
    closest to the centre. Using the near corner for both reads a part 1.57mm
    from its rim as 2.52mm clear.
    """
    corners = (
        (cx - hw, cy - hh),
        (cx + hw, cy - hh),
        (cx + hw, cy + hh),
        (cx - hw, cy + hh),
    )
    nx, ny = _clamp_to_box(a.cx_mm, a.cy_mm, cx, cy, hw, hh)
    d_near = math.hypot(nx - a.cx_mm, ny - a.cy_mm)
    far = max(corners, key=lambda q: math.hypot(q[0] - a.cx_mm, q[1] - a.cy_mm))
    d_far = math.hypot(far[0] - a.cx_mm, far[1] - a.cy_mm)

    if d_near >= a.r_mm:  # box wholly outside the circle
        governing, gap = (nx, ny), d_near - a.r_mm
    elif d_far <= a.r_mm:  # box wholly inside it
        governing, gap = far, a.r_mm - d_far
    else:  # the box straddles the circle; whether it meets the arc is the question
        return _straddling_arc_gap(a, cx, cy, hw, hh)

    if a.full or _within_sweep(
        a, math.atan2(governing[1] - a.cy_mm, governing[0] - a.cx_mm)
    ):
        return gap
    start, end = _on_circle(a, a.start_rad), _on_circle(a, a.end_rad)
    return min(
        _point_box_gap(start[0], start[1], cx, cy, hw, hh),
        _point_box_gap(end[0], end[1], cx, cy, hw, hh),
    )


def box_gap_to_edge(
    design: Design,
    cx_mm: float,
    cy_mm: float,
    half_w_mm: float,
    half_h_mm: float,
) -> float | None:
    """Clearance from a pad's box to the nearest board edge, or None when the
    board has no edge geometry.

    Measured box-to-primitive rather than from the pad's centre. That is not
    fussiness: a 3mm pad lying tangent to a 17mm rim is 0.2mm closer at its
    corner than a centre measurement suggests, and this gate exists to catch
    parts that are too close, so an over-reported clearance is a missed
    finding. Verified against the ICARUS coupon's own pcbnew-side numbers.
    """
    best: float | None = None
    for s in design.edge_segments:
        d = _segment_box_gap(s, cx_mm, cy_mm, half_w_mm, half_h_mm)
        if best is None or d < best:
            best = d
    for a in design.edge_arcs:
        d = _arc_box_gap(a, cx_mm, cy_mm, half_w_mm, half_h_mm)
        if best is None or d < best:
            best = d
    return best
