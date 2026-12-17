"""IPC-2221 trace ampacity, and the radius-sweep method that finds the
narrowest actual copper cross-section around a point.

Origin: measure_j1_ampacity.py (IDEN45's L45 board). KiCad's own
connection_width DRC check is pairwise - it has no notion of several pins
feeding one net in parallel across a barrel, an island, and vias. Scoped
to one layer it reported 18 violations; with MORE copper on the board, it
reported 16. A metric that gets worse as the design improves cannot
decide anything, so the fix measures the physical quantity directly:
sweep a circle around the source, sum how much of its circumference
crosses actual copper on each layer, convert to ampacity, and take the
minimum over the sweep - that is the bottleneck, wherever it is, with no
assumption about which layer or which path carries what.

This module generalizes the method (any design, any point, any layer
set) but not the board-specific decisions the original script hardcoded
per net/connector - which pins form the source, and what current the net
actually needs to carry, are for whatever calls this to decide.
"""

from __future__ import annotations

import itertools
import math

from kforge import ForgeError
from kforge.model import Design
from kforge.model.vias import absolute_pad_center, in_pad_frame
from kforge.model.zones import _point_in_ring, on_copper

_MM2_PER_MIL2 = 1.0 / 1550.0031
_OUTER_LAYERS = ("F.Cu", "B.Cu")
_SIDE_LAYER = {"F": "F.Cu", "B": "B.Cu"}


def _point_to_segment_distance_mm(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> float:
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.hypot(px - x1, py - y1)
    u = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / length_sq))
    return math.hypot(px - (x1 + u * dx), py - (y1 + u * dy))


def _on_pad(design: Design, layer: str, net: str, x_mm: float, y_mm: float) -> bool:
    """Is (x_mm, y_mm) on a `net` pad reaching `layer`. Two known,
    one-directional approximations, both of which can only overstate
    available copper (never understate it), confirmed by cross-checking
    against measure_j1_ampacity.py's real output on the L45 board:

    - Land carries no per-pad layer list (from_pcb.py doesn't parse it),
      so this approximates: a through-hole pad (has its own drill)
      reaches every copper layer; an SMD pad reaches only its
      footprint's own side. A pad genuinely spanning inner layers
      without a drill (rare) is a known gap.
    - Every pad shape (rect, roundrect, circle, oval) is treated as its
      full rectangle, at the angle it lies (in_pad_frame), not its true
      outline - a rounded or circular pad never fills its own bounding
      box's corners, so this can claim a hair more copper there than
      exists. Measured directly: one real roundrect pad accounted for
      essentially the entire ~9% ampacity overstatement seen at one
      non-bottleneck radius during validation (the actual bottleneck
      radius, where no pad was involved, matched the real script's
      reported figure exactly).

    Both approximations bias toward MORE reported margin, not less -
    the opposite of safe for a safety-margin calculation. Anything that
    consumes min_ampacity() and treats its result as a hard pass/fail
    should know this before trusting a close-to-threshold number."""
    for part in design.parts.values():
        for land in part.lands:
            if land.net != net:
                continue
            if not land.drill_mm and _SIDE_LAYER.get(part.side) != layer:
                continue
            cx, cy = absolute_pad_center(part, land)
            dx, dy = in_pad_frame(land, x_mm - cx, y_mm - cy)
            if abs(dx) <= land.size_x_mm / 2 and abs(dy) <= land.size_y_mm / 2:
                return True
    return False


def _distance_to_track_mm(x: float, y: float, t) -> float:
    """From a point to a track's centre line, straight or curved."""
    sx, sy, ex, ey = t.start_x_mm, t.start_y_mm, t.end_x_mm, t.end_y_mm
    if t.mid_x_mm is None or t.mid_y_mm is None:
        return _point_to_segment_distance_mm(x, y, sx, sy, ex, ey)
    mx, my = t.mid_x_mm, t.mid_y_mm
    # The circle through the three points.
    d = 2 * (sx * (my - ey) + mx * (ey - sy) + ex * (sy - my))
    if abs(d) < 1e-12:  # the three are in line: it is a straight track
        return _point_to_segment_distance_mm(x, y, sx, sy, ex, ey)
    s2, m2, e2 = sx * sx + sy * sy, mx * mx + my * my, ex * ex + ey * ey
    cx = (s2 * (my - ey) + m2 * (ey - sy) + e2 * (sy - my)) / d
    cy = (s2 * (ex - mx) + m2 * (sx - ex) + e2 * (mx - sx)) / d
    r = math.hypot(sx - cx, sy - cy)
    from_centre = math.hypot(x - cx, y - cy)
    if from_centre > 1e-12:
        # The nearest point of the whole circle. The chord between the ends
        # cuts the circle in two; the track is the part on the middle
        # point's side of it.
        px, py = cx + (x - cx) * r / from_centre, cy + (y - cy) * r / from_centre

        def side(qx: float, qy: float) -> float:
            return (ex - sx) * (qy - sy) - (ey - sy) * (qx - sx)

        if side(px, py) * side(mx, my) >= 0:
            return abs(from_centre - r)
    return min(math.hypot(x - sx, y - sy), math.hypot(x - ex, y - ey))


def _on_net_copper(
    design: Design, layer: str, net: str, x_mm: float, y_mm: float
) -> bool:
    """Is (x_mm, y_mm) on `net`'s copper on `layer` - a zone fill, a
    routed track, or a footprint pad. All three matter: a connector's
    pins often reach a pour by track, not by sitting directly in it -
    confirmed the hard way, cross-validating against
    measure_j1_ampacity.py's real output on the L45 board found
    zone-fill data alone missed a real routed trace and undercounted a
    reported bottleneck's ampacity."""
    if on_copper(design, layer, x_mm, y_mm, net=net):
        return True
    for t in design.tracks:
        if t.layer != layer or t.net != net:
            continue
        if _distance_to_track_mm(x_mm, y_mm, t) <= t.width_mm / 2:
            return True
    return _on_pad(design, layer, net, x_mm, y_mm)


def ipc2221_ampacity(area_mm2: float, external: bool, dt_c: float) -> float:
    """IPC-2221: I = k * dT^0.44 * A^0.725, A in mil^2. k=0.048 for an
    external (top/bottom) layer, 0.024 for an internal one."""
    if area_mm2 <= 0:
        return 0.0
    a_mil2 = area_mm2 / _MM2_PER_MIL2
    k = 0.048 if external else 0.024
    return k * (dt_c**0.44) * (a_mil2**0.725)


_TAU = 2 * math.pi


def _measure(intervals: list[tuple[float, float]]) -> float:
    """The total angle the union of `intervals` covers. Each is (a, b) with
    a <= b, both in [0, tau]: _wrapped splits one that crosses 0."""
    total, top = 0.0, -1.0
    for a, b in sorted(intervals):
        if b <= top:
            continue
        total += b - max(a, top)
        top = b
    return total


def _wrapped(a: float, b: float) -> list[tuple[float, float]]:
    """The arc from angle a anticlockwise to b, as intervals in [0, tau]."""
    a, b = a % _TAU, b % _TAU
    return [(a, b)] if a <= b else [(a, _TAU), (0.0, b)]


def _in_disc(
    cx: float, cy: float, r: float, ox: float, oy: float, rho: float
) -> list[tuple[float, float]]:
    """The angles at which the circle about (cx, cy) of radius r lies inside
    the disc about (ox, oy) of radius rho."""
    d = math.hypot(ox - cx, oy - cy)
    if d + r <= rho:
        return [(0.0, _TAU)]  # the whole circle is inside the disc
    if d >= r + rho or r >= d + rho or d == 0:
        return []
    half = math.acos(max(-1.0, min(1.0, (r * r + d * d - rho * rho) / (2 * r * d))))
    toward = math.atan2(oy - cy, ox - cx)
    return _wrapped(toward - half, toward + half)


def _in_polygon(
    cx: float, cy: float, r: float, pts: tuple[tuple[float, float], ...]
) -> list[tuple[float, float]]:
    """The angles at which the circle lies inside a polygon (one ring,
    even-odd, as FilledZone keeps it): where the circle crosses the edges,
    and which of the arcs between those crossings are inside."""
    xs = [x for x, _ in pts]
    ys = [y for _, y in pts]
    # The circle misses the polygon's box, or the box lies wholly inside
    # the circle: no crossing, and the circle is outside.
    dx = max(min(xs) - cx, 0.0, cx - max(xs))
    dy = max(min(ys) - cy, 0.0, cy - max(ys))
    if math.hypot(dx, dy) > r:
        return []
    fx = max(abs(min(xs) - cx), abs(max(xs) - cx))
    fy = max(abs(min(ys) - cy), abs(max(ys) - cy))
    if math.hypot(fx, fy) < r:
        return []
    angles = []
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        ex, ey = x1 - x0, y1 - y0
        a = ex * ex + ey * ey
        if a == 0:
            continue
        b = 2 * (ex * (x0 - cx) + ey * (y0 - cy))
        c = (x0 - cx) ** 2 + (y0 - cy) ** 2 - r * r
        disc = b * b - 4 * a * c
        if disc < 0:
            continue
        root = math.sqrt(disc)
        for t in ((-b - root) / (2 * a), (-b + root) / (2 * a)):
            if 0 <= t <= 1:
                angles.append(math.atan2(y0 + t * ey - cy, x0 + t * ex - cx) % _TAU)
    if not angles:
        return [(0.0, _TAU)] if _point_in_ring(cx + r, cy, pts) else []
    angles.sort()
    out = []
    for i, a in enumerate(angles):
        b = angles[i + 1] if i + 1 < len(angles) else angles[0] + _TAU
        if b - a < 1e-12:
            continue
        mid = (a + b) / 2
        if _point_in_ring(cx + r * math.cos(mid), cy + r * math.sin(mid), pts):
            out.extend(_wrapped(a, b))
    return out


def _rect(
    x: float, y: float, ux: float, uy: float, half_u: float, half_v: float
) -> tuple[tuple[float, float], ...]:
    """The corners of a rectangle centred on (x, y), half_u along the unit
    direction (ux, uy) and half_v across it."""
    vx, vy = -uy, ux
    return tuple(
        (
            x + su * half_u * ux + sv * half_v * vx,
            y + su * half_u * uy + sv * half_v * vy,
        )
        for su, sv in ((-1, -1), (1, -1), (1, 1), (-1, 1))
    )


def _track_points(t) -> list[tuple[float, float]]:
    """A track's centre line as points: its two ends, or a curved track cut
    into 16 straight pieces."""
    sx, sy, ex, ey = t.start_x_mm, t.start_y_mm, t.end_x_mm, t.end_y_mm
    if t.mid_x_mm is None or t.mid_y_mm is None:
        return [(sx, sy), (ex, ey)]
    mx, my = t.mid_x_mm, t.mid_y_mm
    d = 2 * (sx * (my - ey) + mx * (ey - sy) + ex * (sy - my))
    if abs(d) < 1e-12:
        return [(sx, sy), (ex, ey)]
    s2, m2, e2 = sx * sx + sy * sy, mx * mx + my * my, ex * ex + ey * ey
    ox = (s2 * (my - ey) + m2 * (ey - sy) + e2 * (sy - my)) / d
    oy = (s2 * (ex - mx) + m2 * (sx - ex) + e2 * (mx - sx)) / d
    rad = math.hypot(sx - ox, sy - oy)
    a0 = math.atan2(sy - oy, sx - ox)
    am = (math.atan2(my - oy, mx - ox) - a0) % _TAU
    a1 = (math.atan2(ey - oy, ex - ox) - a0) % _TAU
    sweep = a1 if am <= a1 else a1 - _TAU  # the way that passes the middle
    return [
        (
            ox + rad * math.cos(a0 + sweep * k / 16),
            oy + rad * math.sin(a0 + sweep * k / 16),
        )
        for k in range(17)
    ]


def _copper_shapes(design: Design, layer: str, net: str) -> tuple[list, list]:
    """`net`'s copper on `layer` as (discs, polygons): discs as
    (x, y, radius), polygons as point rings. A track is a rectangle along
    each straight piece and a disc at each end of one; a pad is its
    rectangle at the angle it lies, or a disc when round (see _on_pad for
    which pads reach which layer); a zone fill is its polygon."""
    discs: list[tuple[float, float, float]] = []
    polys: list[tuple[tuple[float, float], ...]] = [
        z.points for z in design.zones if z.layer == layer and z.net == net
    ]
    for t in design.tracks:
        if t.layer != layer or t.net != net:
            continue
        half = t.width_mm / 2
        pts = _track_points(t)
        for x, y in pts:
            discs.append((x, y, half))
        for (x0, y0), (x1, y1) in itertools.pairwise(pts):
            length = math.hypot(x1 - x0, y1 - y0)
            if length > 0:
                polys.append(
                    _rect(
                        (x0 + x1) / 2,
                        (y0 + y1) / 2,
                        (x1 - x0) / length,
                        (y1 - y0) / length,
                        length / 2,
                        half,
                    )
                )
    for part in design.parts.values():
        for land in part.lands:
            if land.net != net:
                continue
            if not land.drill_mm and _SIDE_LAYER.get(part.side) != layer:
                continue
            x, y = absolute_pad_center(part, land)
            if land.shape == "circle":
                discs.append((x, y, land.size_x_mm / 2))
                continue
            # in_pad_frame takes the board direction (cos, -sin) to the
            # pad's own x axis.
            rad = math.radians(land.rotation_deg)
            polys.append(
                _rect(
                    x,
                    y,
                    math.cos(rad),
                    -math.sin(rad),
                    land.size_x_mm / 2,
                    land.size_y_mm / 2,
                )
            )
    return discs, polys


def _arc_copper_mm2(
    shapes: tuple[list, list],
    cx_mm: float,
    cy_mm: float,
    r_mm: float,
    thickness_mm: float,
) -> float:
    """Copper cross-section (mm^2) a circle of radius r_mm around
    (cx_mm, cy_mm) crosses on one layer: the length of the circle that
    lies on the copper (_copper_shapes, one net's only), times thickness.
    Must be net-restricted, not "any copper" - a different net's plane
    sitting next to the source is not part of this net's current path.

    The crossings are worked out exactly, not sampled: a circle sampled at
    a fixed number of points spaced them 0.35 mm apart 20 mm out, so a
    thin track fell between two samples or counted a whole sample's arc.
    A track that crosses the circle at a slant still counts the slanted
    length, more than its width."""
    discs, polys = shapes
    intervals: list[tuple[float, float]] = []
    for x, y, rho in discs:
        intervals.extend(_in_disc(cx_mm, cy_mm, r_mm, x, y, rho))
    for pts in polys:
        intervals.extend(_in_polygon(cx_mm, cy_mm, r_mm, pts))
    return r_mm * _measure(intervals) * thickness_mm


def min_ampacity(
    design: Design,
    layers: tuple[str, ...],
    net: str,
    cx_mm: float,
    cy_mm: float,
    r_min_mm: float,
    r_max_mm: float,
    dt_c: float,
    r_step_mm: float = 0.05,
) -> tuple[float, float]:
    """Sweep concentric circles from r_min_mm to r_max_mm around
    (cx_mm, cy_mm); return (minimum total IPC-2221 ampacity in amps, the
    radius it occurs at) - summed across all given layers in parallel,
    since every electron leaving the centre crosses each circle exactly
    once regardless of which layer or path it takes.

    `net` restricts every query to that net's own copper. This matters:
    a different net's plane (a GND pour, say) sitting next to the source
    is not part of this net's current path, and counting it would silently
    overstate the margin - confirmed the hard way, by cross-validating
    against measure_j1_ampacity.py's real output on the L45 board and
    finding kforge's first cut (an unfiltered "any copper" query) came out
    roughly 4x too high specifically because it counted the GND pour next
    to a +12V connector.

    r_min_mm must clear every source pin/pad - a circle that doesn't
    enclose the source isn't a cut, nothing crosses it, and the
    "bottleneck" would be stray copper between the pins rather than the
    path out. Computing that clearance is the caller's job; this
    function only sweeps and measures.
    """
    thickness = design.stackup.copper_thickness_mm
    shapes = {layer: _copper_shapes(design, layer, net) for layer in layers}
    best_amps: float | None = None
    best_r = r_min_mm
    r = r_min_mm
    while r <= r_max_mm + 1e-9:
        total_amps = 0.0
        for layer in layers:
            t = thickness.get(layer)
            if not t:
                continue
            area = _arc_copper_mm2(shapes[layer], cx_mm, cy_mm, r, t)
            total_amps += ipc2221_ampacity(area, layer in _OUTER_LAYERS, dt_c)
        if best_amps is None or total_amps < best_amps:
            best_amps, best_r = total_amps, r
        r += r_step_mm
    return best_amps or 0.0, best_r


_CLEARANCE_MM = 0.2


def source_cluster(design: Design, ref: str, net: str) -> tuple[float, float, float]:
    """The (centre_x, centre_y, r_min) of `ref`'s pads on `net`: the
    centroid of those pads, and the smallest sweep radius that clears
    every one of them. A circle that doesn't enclose the source isn't a
    cut - nothing crosses it, and the "bottleneck" would be stray copper
    between the pins rather than the path out."""
    part = design.parts.get(ref)
    if part is None:
        raise ForgeError(f"no part {ref!r} on this board")
    pads = [land for land in part.lands if land.net == net]
    if not pads:
        raise ForgeError(f"{ref} has no pads on net {net!r}")

    centres = [absolute_pad_center(part, land) for land in pads]
    cx = sum(c[0] for c in centres) / len(centres)
    cy = sum(c[1] for c in centres) / len(centres)

    r_min = 0.0
    for land, (px, py) in zip(pads, centres):
        half = max(land.size_x_mm, land.size_y_mm) / 2
        r_min = max(r_min, math.hypot(px - cx, py - cy) + half)
    return cx, cy, r_min + _CLEARANCE_MM


def far_end(design, net: str, source: str, cx: float, cy: float) -> float | None:
    """How far from (cx, cy) the net's farthest pad is, the source's own
    left out; None when no other part has a pad on it."""
    far = None
    for ref, part in design.parts.items():
        if ref == source:
            continue
        for land in part.lands:
            if land.net == net:
                x, y = absolute_pad_center(part, land)
                d = math.hypot(x - cx, y - cy)
                far = d if far is None else max(far, d)
    return far


def reach(design: Design, net: str, ref: str, cx: float, cy: float) -> float | None:
    """How far from (cx, cy) the nearest of `ref`'s pads on `net` is: where
    the current reaches that part. None when it has none."""
    part = design.parts.get(ref)
    if part is None:
        return None
    found = [
        math.hypot(x - cx, y - cy)
        for x, y in (
            absolute_pad_center(part, land) for land in part.lands if land.net == net
        )
    ]
    return min(found) if found else None
