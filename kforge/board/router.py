"""What board route tells Freerouting beyond KiCad's own Specctra export.

KiCad's export leaves out a pad's own clearance and treats a pour as no
obstacle, so kforge adds keep-outs and clearance classes to the router's
input (kforge.board._keep_clear and _pin_clearances). This module reads
what those need from the board with kforge's own reader, so it is the
same on KiCad 10 and 11: no pcbnew, no IPC.

Everything here is in the router's frame: micrometres, y up, as KiCad's
export writes it.
"""

from __future__ import annotations

import math
import re

import pyclipper

from kforge.model import Design, Land, Part
from kforge.model.outline import box_gap_to_edge
from kforge.model.vias import absolute_pad_center, absolute_point, box_half_extents

POUR_EDGE_NM = 600_000  # the open strip inside a pour's outline

_INNER = re.compile(r"In(\d+)\.Cu")


def _kiround(v: float) -> int:
    """Round half away from zero, as KiCad's KiROUND does."""
    return int(math.copysign(math.floor(abs(v) + 0.5), v))


def _nm(mm: float) -> int:
    return _kiround(mm * 1e6)


def _um(nm: int) -> int:
    # As the export frame takes it: the nearest micrometre (Python rounds a
    # half to even, which the pcbnew helpers this replaced did too).
    return round(nm / 1000.0)


def copper_stack(design: Design) -> list[str]:
    """The board's copper layers top to bottom: F.Cu, In1.Cu.., B.Cu."""

    def depth(name: str) -> int:
        if name == "F.Cu":
            return 0
        m = _INNER.fullmatch(name)
        return int(m.group(1)) if m else 10_000

    return sorted(design.stackup.copper_layers, key=depth)


def _copper_of(design: Design, declared: tuple[str, ...], *, npth: bool = False):
    """The copper layers a pad or zone is on, top to bottom, as the export
    names them. A non-plated hole's "*.Cu" is its outer layers only, which
    is all the copper KiCad gives it."""
    stack = copper_stack(design)
    on: set[str] = set()
    for name in declared:
        if name == "*.Cu":
            on |= {"F.Cu", "B.Cu"} if npth else set(stack)
        elif name == "F&B.Cu":
            on |= {"F.Cu", "B.Cu"}
        elif name.endswith(".Cu"):
            on.add(name)
    shown = design.stackup.layer_names
    return [shown.get(n, n) for n in stack if n in on]


def _box_nm(land: Land) -> tuple[int, int]:
    """Width and height of the box, square to the board, that holds the
    pad at its angle, in nm: what pcbnew's PAD::GetBoundingBox gives for
    the pad shapes kforge meets. A rounded corner is kept round, so an
    oblique round-rectangle's box is the curve's, not its corners'."""
    w, h = _nm(land.size_x_mm), _nm(land.size_y_mm)
    if land.shape == "circle":
        return w, w
    if land.shape == "oval":
        r = min(w, h) / 2
    elif land.shape == "roundrect":
        r = land.roundrect_rratio * min(w, h)
    else:
        r = 0.0
    rad = math.radians(land.rotation_deg)
    c, s = abs(math.cos(rad)), abs(math.sin(rad))
    # A square angle's sine or cosine is not quite 0 in floating point.
    c, s = (0.0 if c < 1e-9 else c), (0.0 if s < 1e-9 else s)
    a, b = w / 2 - r, h / 2 - r
    return (
        _kiround(2 * (a * c + b * s + r)),
        _kiround(2 * (a * s + b * c + r)),
    )


def _centre_nm(part: Part, land: Land) -> tuple[int, int]:
    """A pad's centre on the board in nm, as KiCad places it: its offset in
    the footprint, turned by the footprint's angle, rounded to the nm."""
    if not part.rotation_deg or part.rotation_deg % 360 == 0:
        return _nm(part.x_mm) + _nm(land.x_mm), _nm(part.y_mm) + _nm(land.y_mm)
    origin = Part(ref=part.ref, rotation_deg=part.rotation_deg)
    dx, dy = absolute_point(origin, _nm(land.x_mm), _nm(land.y_mm))
    return _nm(part.x_mm) + _kiround(dx), _nm(part.y_mm) + _kiround(dy)


def _by_reference(design: Design) -> list[Part]:
    # As pcbnew sorted its footprints: by reference, the board's order
    # among footprints that share one.
    return sorted(design.parts.values(), key=lambda p: p.ref)


def keep_clear_pads(design: Design) -> list[dict]:
    """Pads with no net and a clearance of their own (a fiducial, a bare
    mounting pad), as circles in the router's frame. KiCad's Specctra export
    drops a pad's own clearance, so the router ran tracks through a
    fiducial's bare ring. Nothing is routed to a pad with no net, so a
    keepout over it costs nothing; a pad on a net cannot have one, the
    router must reach it. Each circle is the pad's box grown by that
    clearance."""
    out = []
    for part in _by_reference(design):
        for land in part.lands:
            if not land.clearance_mm or land.net is not None:
                continue
            x, y = _centre_nm(part, land)
            w, h = _box_nm(land)
            npth = land.pad_type == "np_thru_hole"
            out.append(
                {
                    "layers": _copper_of(design, land.layers, npth=npth),
                    "x_um": _um(x),
                    "y_um": _um(-y),
                    "diameter_um": _um(max(w, h) + 2 * _nm(land.clearance_mm)),
                }
            )
    return out


def own_clearance_pins(design: Design) -> list[dict]:
    """Pads on a net with a clearance of their own, by part and pad number,
    in micrometres. KiCad's Specctra export drops it, and the router cannot
    be kept off a pad it must reach; it takes a clearance class per pin
    instead. A pad whose number its part repeats is left out: the export
    names those pins apart, and which one is which is not known here."""
    out = []
    for part in _by_reference(design):
        numbers = [land.number for land in part.lands]
        for land in part.lands:
            if not land.clearance_mm or land.net is None:
                continue
            if numbers.count(land.number) > 1:
                continue
            out.append(
                {
                    "ref": part.ref,
                    "pin": land.number,
                    "clearance_um": _um(_nm(land.clearance_mm)),
                }
            )
    return out


def pads_inside_edge(design: Design, edge_mm: float) -> list[str]:
    """The pads on a net whose copper comes nearer the board edge than
    edge_mm, as "REF:NUMBER". The router keeps every trace that far from
    the edge and Freerouting 2.4.1 makes no exception for a pad (its board
    outline is an obstacle to everything), so it cannot reach these: a
    fanout stub has to lead out of the band first. Measured from the box
    that holds the pad, which can only make a pad look nearer, never
    farther."""
    out = []
    for part in _by_reference(design):
        for land in part.lands:
            if land.net is None or land.pad_type == "np_thru_hole":
                continue
            hw, hh = box_half_extents(land)
            cx, cy = absolute_pad_center(part, land)
            gap = box_gap_to_edge(design, cx, cy, hw, hh)
            name = f"{part.ref}:{land.number}"
            if gap is not None and gap < edge_mm - 1e-6 and name not in out:
                out.append(name)
    return out


def inset(rings_nm: list[list[tuple[int, int]]], amount_nm: int) -> list[list]:
    """The outlines left when a polygon (its outline, then any holes) is
    shrunk by amount_nm with every corner chamfered: pcbnew's
    SHAPE_POLY_SET::Inflate(-amount, CHAMFER_ALL_CORNERS), on Clipper's
    square join, which cuts each corner at the offset distance as KiCad's
    does. Holes in the result are left out, as the pours' were."""
    paths = []
    for i, ring in enumerate(rings_nm):
        if len(ring) < 3:
            continue
        # Clipper wants the outline one way round and each hole the other.
        if pyclipper.Orientation(ring) != (i == 0):
            ring = ring[::-1]
        paths.append(ring)
    if not paths:
        return []
    offset = pyclipper.PyclipperOffset()
    offset.AddPaths(paths, pyclipper.JT_SQUARE, pyclipper.ET_CLOSEDPOLYGON)
    tree = offset.Execute2(-amount_nm)
    out = []

    def walk(node) -> None:
        for child in node.Childs:
            if not child.IsHole:
                out.append(_from_the_top([(int(x), int(y)) for x, y in child.Contour]))
            walk(child)

    walk(tree)
    return out


def _from_the_top(ring: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """The ring started where KiCad's polygon engine (Clipper2) starts it,
    which pyclipper (Clipper1) does not: just after the topmost corner, or
    after the left end of a level top edge, the rightmost such when there
    are several. The polygon is the same either way; starting where pcbnew
    did keeps the router's input as pcbnew wrote it. Checked against
    pcbnew on every pour of the boards kforge was proven on; a piece split
    off at a neck can still start elsewhere."""
    top = min(y for _, y in ring)
    n = len(ring)
    firsts = [
        i
        for i, (_, y) in enumerate(ring)
        if y == top and ring[i - 1][1] != top  # where a run along the top begins
    ]
    if not firsts:
        return ring
    first = max(firsts, key=lambda i: ring[i][0])
    at = (first + 1) % n
    return ring[at:] + ring[:at]


def pour_outlines(design: Design) -> list[dict]:
    """Each kforge:pour zone's outline on its layers, in the router's frame.
    The router does not treat a pour as an obstacle: on dyad.ink Rev B main
    it ran other nets across the VBAT pour on F.Cu and cut it in three
    (2026-12-12), so it is kept clear of, like a fiducial's ring.

    Inset, so a strip along the edge is left open: there the router can
    bring the pour's own net onto it (KiCad hands the router the pour as
    that net's plane copper), and another net there only trims the fill's
    edge. An L or a T can come apart into several pieces when inset: each
    is kept clear of. Keeping only the first left a column of dyad.ink Rev
    B's SYS pour open, and the router cut it (2026-12-13)."""
    out = []
    for zone in design.zone_outlines:
        if not zone.name.startswith("kforge:pour:"):
            continue
        rings = [[(_nm(x), _nm(y)) for x, y in ring] for ring in zone.outline]
        layers = _copper_of(design, zone.layers)
        for piece in inset(rings, POUR_EDGE_NM):
            out.append(
                {
                    "layers": layers,
                    "points_um": [[_um(x), _um(-y)] for x, y in piece],
                }
            )
    return out
