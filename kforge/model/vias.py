"""Detect vias sitting inside SMD pads - "via-in-pad" - a real fab hazard
when unprotected: see kforge.gates.pcb_viapad for why. Detection only;
this module never judges whether protection is adequate.
"""

from __future__ import annotations

import math

from kforge.model import Design, Land, Part


def absolute_pad_center(part: Part, land: Land) -> tuple[float, float]:
    """A pad's board-absolute centre: its footprint-local (land.x_mm,
    land.y_mm) offset, rotated by the footprint's own placement angle and
    translated by the footprint's absolute position. Pad-local rotation
    (a pad's own `(at x y rot)` third value) isn't modelled - from_pcb.py
    doesn't parse it either, so this inherits that existing gap rather
    than introducing a new one.

    The angle is negated because KiCad's board file is a Y-down frame: a
    stored placement angle of +90 turns pad offsets clockwise there, the
    opposite of the standard counter-clockwise matrix. Rotating the wrong
    way mirrors every pad of a rotated footprint across the footprint
    origin, which put a phantom J4 pad on top of an unrelated via and
    reported via-in-pad on a board that has none."""
    return absolute_point(part, land.x_mm, land.y_mm)


def absolute_point(part: Part, x_mm: float, y_mm: float) -> tuple[float, float]:
    """A footprint-frame point in board coordinates: rotated by the part's
    placement angle (negated, as above) and translated by its position. A
    back-side footprint needs nothing more: the board file already stores
    its pads and graphics flipped, in that same frame."""
    rad = math.radians(-(part.rotation_deg or 0.0))
    cos_r, sin_r = math.cos(rad), math.sin(rad)
    return (
        part.x_mm + (x_mm * cos_r - y_mm * sin_r),
        part.y_mm + (x_mm * sin_r + y_mm * cos_r),
    )


def box_half_extents(land: Land) -> tuple[float, float]:
    """The (half_width, half_height) of the box, square to the board, that
    just holds a pad at the angle it lies. A board file stores each pad's
    angle with its part's already in it, so that angle alone says how the
    pad lies. Exact at 0, 90, 180 and 270, where the box is the pad; at any
    other angle the box is larger than the pad, so a distance measured from
    it to something else can only come out too small, never too large.

    An oblique pad once kept its unrotated box: a
    3 x 0.5 mm pad at 45 degrees, crossing the board edge, measured 0.95 mm
    clear of it.

    It once used the part's angle, which is wrong for a pad that also turns
    within its footprint: 34 of 2129 pads on three boards, among them an
    FFC connector's tabs on B.Cu, whose vias PCB-VIAPAD misjudged."""
    rad = math.radians(land.rotation_deg)
    cos_r, sin_r = abs(math.cos(rad)), abs(math.sin(rad))
    # A square angle's sine or cosine is not quite 0 in floating point.
    cos_r, sin_r = round(cos_r, 12), round(sin_r, 12)
    hw, hh = land.size_x_mm / 2, land.size_y_mm / 2
    return hw * cos_r + hh * sin_r, hw * sin_r + hh * cos_r


def pad_gap_mm(part_a: Part, land_a: Land, part_b: Part, land_b: Land) -> float:
    """The clear distance between two pads, edge to edge, 0.0 when they
    touch or overlap: the least length of track that could join them. Each
    pad is taken as its box (box_half_extents), so at an oblique angle the
    gap can only come out too small, never too large."""
    (ax, ay), (bx, by) = (
        absolute_pad_center(part_a, land_a),
        absolute_pad_center(part_b, land_b),
    )
    (aw, ah), (bw, bh) = box_half_extents(land_a), box_half_extents(land_b)
    return math.hypot(
        max(0.0, abs(ax - bx) - aw - bw), max(0.0, abs(ay - by) - ah - bh)
    )


def in_pad_frame(land: Land, dx: float, dy: float) -> tuple[float, float]:
    """An offset from a pad's centre, in board space, turned into the pad's
    own axes, where the pad is its plain size_x by size_y. This is how to
    ask whether a point is on a pad at any angle: the box above is only its
    outer bound. It undoes the turn absolute_pad_center applies."""
    rad = math.radians(land.rotation_deg)
    cos_r, sin_r = math.cos(rad), math.sin(rad)
    return dx * cos_r - dy * sin_r, dx * sin_r + dy * cos_r


def vias_in_pads(design: Design) -> tuple[tuple[str, str], ...]:
    """(part_ref, pad_number) pairs where a via's centre sits on an SMD
    pad's copper as it lies on the board, at whatever angle (in_pad_frame):
    a round, oval or roundrect pad by its own outline, not its bounding
    box.
    A pad with its own drill is through-hole, not SMD, and is skipped -
    via-in-pad is specifically an SMD phenomenon."""
    hits = []
    for part in design.parts.values():
        for land in part.lands:
            if land.drill_mm:
                continue
            cx, cy = absolute_pad_center(part, land)
            hw, hh = land.size_x_mm / 2, land.size_y_mm / 2
            for via in design.vias:
                dx, dy = in_pad_frame(land, via.x_mm - cx, via.y_mm - cy)
                if _on_land(dx, dy, hw, hh, land):
                    hits.append((part.ref, land.number))
                    break
    return tuple(hits)


def _distance_to_land(
    dx: float, dy: float, hw: float, hh: float, shape: str, rratio: float = 0.0
) -> float:
    """From a point (dx, dy) off a pad's centre to the pad's copper, 0.0
    inside it. Every shape is a box with rounded corners: a circle or oval
    rounds by half its short side (a capsule), a roundrect by its rratio,
    a rect not at all. Custom and trapezoid pads are measured as their box,
    which can only overstate them."""
    if shape in ("circle", "oval"):
        r = min(hw, hh)
    elif shape == "roundrect":
        r = min(rratio, 0.5) * 2 * min(hw, hh)
    else:
        r = 0.0
    ax, ay = max(abs(dx) - (hw - r), 0.0), max(abs(dy) - (hh - r), 0.0)
    return max(math.hypot(ax, ay) - r, 0.0)


def _on_land(dx: float, dy: float, hw: float, hh: float, land: Land) -> bool:
    """Whether a point, in the pad's own frame, lies on its copper."""
    if abs(dx) > hw or abs(dy) > hh:
        return False
    return _distance_to_land(dx, dy, hw, hh, land.shape, land.roundrect_rratio) == 0


def vias_touching_pads(design: Design) -> tuple[tuple[str, str], ...]:
    """(part_ref, pad_number) pairs where a via's ring reaches an SMD pad's
    copper while its centre stays outside the pad (vias_in_pads has those).
    A ring that only meets the pad edge counts: the pad's mask aperture
    leaves no web between them. A via whose file gives no size is not
    judged."""
    hits = []
    for part in design.parts.values():
        for land in part.lands:
            if land.drill_mm:
                continue
            cx, cy = absolute_pad_center(part, land)
            hw, hh = land.size_x_mm / 2, land.size_y_mm / 2
            for via in design.vias:
                if not via.size_mm:
                    continue
                dx, dy = in_pad_frame(land, via.x_mm - cx, via.y_mm - cy)
                if _on_land(dx, dy, hw, hh, land):
                    continue
                gap = _distance_to_land(
                    dx, dy, hw, hh, land.shape, land.roundrect_rratio
                )
                if gap <= via.size_mm / 2:
                    hits.append((part.ref, land.number))
                    break
    return tuple(hits)
