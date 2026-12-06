"""Query filled copper-zone geometry: is this point on copper, on this
layer. Reads only what KiCad already computed and saved, which is
sufficient (fills are already thermal-relief-baked and priority-resolved
against other zones by the time they're written) and what it can't tell
kforge (a zone can be legitimately unfilled; fill staleness - a board
edited since its last fill - is invisible in the file).
"""

from __future__ import annotations

from kforge.model import Design


def _point_in_ring(x: float, y: float, points: tuple[tuple[float, float], ...]) -> bool:
    """Even-odd ray-cast point-in-polygon over one flat contour. KiCad
    fractures holes (thermal reliefs, other-net clearance) into
    slit-connected single rings before saving fill data, so this needs
    no separate hole handling - see the design doc. The half-open
    y-comparison is what keeps a ray passing exactly through a fracture
    slit from being double-counted."""
    inside = False
    x1, y1 = points[-1]
    for x2, y2 in points:
        if (y1 > y) != (y2 > y):
            x_at_y = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_at_y:
                inside = not inside
        x1, y1 = x2, y2
    return inside


def on_copper(
    design: Design, layer: str, x_mm: float, y_mm: float, net: str | None = None
) -> bool:
    """Does a zone's fill on `layer` cover (x_mm, y_mm). `net=None`
    (default) matches copper of any net - the right question for "is
    this location isolated from copper at all". A net name restricts to
    that net's own fill only - the right question for "does this net's
    copper reach here", which a different net's plane sitting nearby must
    never answer yes to (measure_j1_ampacity.py's whole method depends on
    this: a GND pour beside a +12V connector is not part of +12V's
    current path). A bounding-box check rejects most zones before the
    exact ray-cast - real boards carry tens of thousands of fill points
    in total (see the design doc's performance section)."""
    for z in design.zones:
        if z.layer != layer:
            continue
        if net is not None and z.net != net:
            continue
        if not (z.min_x_mm <= x_mm <= z.max_x_mm and z.min_y_mm <= y_mm <= z.max_y_mm):
            continue
        if _point_in_ring(x_mm, y_mm, z.points):
            return True
    return False
