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

import math

from kforge.model import Design
from kforge.model.vias import absolute_pad_center, in_pad_frame
from kforge.model.zones import on_copper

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


def _arc_copper_mm2(
    design: Design,
    layer: str,
    net: str,
    cx_mm: float,
    cy_mm: float,
    r_mm: float,
    thickness_mm: float,
    samples: int,
) -> float:
    """Copper cross-section (mm^2) a circle of radius r_mm around
    (cx_mm, cy_mm) crosses on one layer, restricted to `net`: the
    fraction of the circumference that's on that net's copper, times the
    circumference, times thickness. Must be net-restricted, not "any
    copper" - a different net's plane sitting next to the source is not
    part of this net's current path."""
    hits = 0
    for k in range(samples):
        a = 2 * math.pi * k / samples
        x, y = cx_mm + r_mm * math.cos(a), cy_mm + r_mm * math.sin(a)
        if _on_net_copper(design, layer, net, x, y):
            hits += 1
    arc_length_mm = 2 * math.pi * r_mm * hits / samples
    return arc_length_mm * thickness_mm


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
    samples: int = 1440,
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
    best_amps: float | None = None
    best_r = r_min_mm
    r = r_min_mm
    while r <= r_max_mm + 1e-9:
        total_amps = 0.0
        for layer in layers:
            t = thickness.get(layer)
            if not t:
                continue
            area = _arc_copper_mm2(design, layer, net, cx_mm, cy_mm, r, t, samples)
            total_amps += ipc2221_ampacity(area, layer in _OUTER_LAYERS, dt_c)
        if best_amps is None or total_amps < best_amps:
            best_amps, best_r = total_amps, r
        r += r_step_mm
    return best_amps or 0.0, best_r
