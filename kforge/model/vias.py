"""Detect vias sitting inside SMD pads - "via-in-pad" - a real fab hazard
when unprotected: see kforge.gates.pcb_viapad for why - and measure the
solder mask a tented via keeps between its hole and the nearest mask
opening (mask_webs). Detection and measurement only; this module never
judges whether protection or a margin is adequate.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

from kforge.model import Design, Land, Part, Via
from kforge.model.zones import _point_in_ring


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
    it to something else can only come out too small, never too large. It is
    centred on the pad's place, so a custom pad's reaches as far on both
    sides as the shapes it draws do on the further one.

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
    for d in land.drawn:
        hw = max(hw, *(abs(x) + d.width_mm / 2 for x, _ in d.points))
        hh = max(hh, *(abs(y) + d.width_mm / 2 for _, y in d.points))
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


def has_copper(land: Land) -> bool:
    """Whether a land is a pad: it lists a copper layer ("F.Cu", "*.Cu",
    "In1.Cu", ...). A paste-only or mask-only aperture is not; footprints
    split an exposed pad's paste into such windows. A land that lists no
    layers at all is taken as copper."""
    return not land.layers or any(layer.endswith(".Cu") for layer in land.layers)


def vias_in_pads(design: Design) -> tuple[tuple[str, str], ...]:
    """(part_ref, pad_number) pairs where a via's centre sits on an SMD
    pad's copper as it lies on the board, at whatever angle (in_pad_frame):
    a round, oval or roundrect pad by its own outline, not its bounding
    box.
    A pad with its own drill is through-hole, not SMD, and is skipped -
    via-in-pad is specifically an SMD phenomenon - and so is an aperture
    with no copper (has_copper)."""
    hits = []
    for part in design.parts.values():
        for land in part.lands:
            if land.drill_mm or not has_copper(land):
                continue
            cx, cy = absolute_pad_center(part, land)
            for via in design.vias:
                dx, dy = in_pad_frame(land, via.x_mm - cx, via.y_mm - cy)
                if on_land(dx, dy, land):
                    hits.append((part.ref, land.number))
                    break
    return tuple(hits)


def _corner_radius(hw: float, hh: float, shape: str, rratio: float = 0.0) -> float:
    """The radius a pad's corners are rounded by: half its short side for a
    circle or oval (a capsule), its rratio of the short side for a
    roundrect, none for any other shape."""
    if shape in ("circle", "oval"):
        return min(hw, hh)
    if shape == "roundrect":
        return min(rratio, 0.5) * 2 * min(hw, hh)
    return 0.0


def _distance_to_box(dx: float, dy: float, hw: float, hh: float, r: float) -> float:
    """From a point (dx, dy) off a box's centre to the box, its corners
    rounded by r; 0.0 inside it."""
    ax, ay = max(abs(dx) - (hw - r), 0.0), max(abs(dy) - (hh - r), 0.0)
    return max(math.hypot(ax, ay) - r, 0.0)


def distance_to_land(dx: float, dy: float, land: Land) -> float:
    """From a point (dx, dy) off a pad's place, in the pad's own frame, to
    its copper, 0.0 inside it. Every shape is a box with rounded corners
    (_corner_radius), and a custom pad is its anchor's box and all it draws.
    A trapezoid or chamfered pad is measured as its box, which can only
    overstate it."""
    hw, hh = land.size_x_mm / 2, land.size_y_mm / 2
    r = _corner_radius(hw, hh, land.shape, land.roundrect_rratio)
    return min(_distance_to_box(dx, dy, hw, hh, r), _distance_to_drawn(dx, dy, land))


def _distance_to_drawn(dx: float, dy: float, land: Land) -> float:
    """The same distance to the shapes a custom pad draws; inf for a pad
    that draws none."""
    return min(
        (
            _Shape(d.points, d.width_mm, d.filled, "").distance(dx, dy)[0]
            for d in land.drawn
        ),
        default=math.inf,
    )


# A board file holds lengths to the nanometre; float arithmetic on them is
# off by far less than this, and a gap that is exactly a ring's radius in
# the file must read as touching.
TOUCH_TOLERANCE_MM = 1e-9


def _ring_reaches(gap: float, via: Via) -> bool:
    """Whether a via's ring reaches something `gap` from its centre: a ring
    that only meets it counts, float error aside."""
    return bool(via.size_mm) and gap <= via.size_mm / 2 + TOUCH_TOLERANCE_MM


def on_land(dx: float, dy: float, land: Land) -> bool:
    """Whether a point, in the pad's own frame, lies on its copper."""
    outside = abs(dx) > land.size_x_mm / 2 or abs(dy) > land.size_y_mm / 2
    if outside and not land.drawn:
        return False
    return distance_to_land(dx, dy, land) == 0


def vias_touching_pads(design: Design) -> tuple[tuple[str, str], ...]:
    """(part_ref, pad_number) pairs where a via's ring reaches an SMD pad's
    copper while its centre stays outside the pad (vias_in_pads has those).
    A ring that only meets the pad edge counts: the pad's mask aperture
    leaves no web between them. A via whose file gives no size is not
    judged."""
    hits = []
    for part in design.parts.values():
        for land in part.lands:
            if land.drill_mm or not has_copper(land):
                continue
            cx, cy = absolute_pad_center(part, land)
            for via in design.vias:
                if not via.size_mm:
                    continue
                dx, dy = in_pad_frame(land, via.x_mm - cx, via.y_mm - cy)
                if on_land(dx, dy, land):
                    continue
                if _ring_reaches(distance_to_land(dx, dy, land), via):
                    hits.append((part.ref, land.number))
                    break
    return tuple(hits)


# --- the mask web between a tented via's hole and the nearest opening

FACES = ("F", "B")


def via_tented(design: Design, via: Via, face: str) -> bool:
    """Whether solder mask covers `via` on `face` ("F" or "B"): the via's
    own (tenting ...) where it says, the board's otherwise."""
    own = via.tented_front if face == "F" else via.tented_back
    if own is not None:
        return own
    return design.tent_front if face == "F" else design.tent_back


def _reaches(via: Via, face: str) -> bool:
    """Whether a via comes out on `face`: a blind via may not."""
    return (via.top_layer if face == "F" else via.bottom_layer) == f"{face}.Cu"


def pad_mask_expansion(design: Design, part: Part, land: Land) -> float:
    """How far a pad's mask opening grows past its copper: the pad's own
    solder_mask_margin, else its footprint's, else the board's
    pad_to_mask_clearance, as pcbnew's PAD.GetSolderMaskExpansion takes them."""
    for margin in (land.mask_margin_mm, part.mask_margin_mm):
        if margin is not None:
            return margin
    return design.mask_expansion_mm


def _opens_mask(land: Land, face: str) -> bool:
    return any(layer in (f"{face}.Mask", "*.Mask", "F&B.Mask") for layer in land.layers)


def _on_or_touching(via: Via, part: Part, land: Land) -> bool:
    """Whether `via` sits on this SMD pad or its ring reaches it: the pairs
    vias_in_pads and vias_touching_pads report, the pad's own business."""
    if land.drill_mm or not has_copper(land):
        return False
    cx, cy = absolute_pad_center(part, land)
    dx, dy = in_pad_frame(land, via.x_mm - cx, via.y_mm - cy)
    if on_land(dx, dy, land):
        return True
    return _ring_reaches(distance_to_land(dx, dy, land), via)


@dataclass(frozen=True)
class MaskWeb:
    """The solder mask a tented via keeps on one face: from its drill rim
    (centre distance less the drill's radius) to the nearest mask opening
    there. Negative when the opening reaches over the hole."""

    via: Via
    face: str  # "F" | "B"
    margin_mm: float | None  # None when the face has no opening at all
    opening: str = ""  # what the nearest opening is: "pad U1:3", ...
    at: tuple[float, float] | None = None  # the opening's nearest point


class _Pad:
    """A pad's mask opening: its copper grown by its mask expansion."""

    def __init__(self, design: Design, part: Part, land: Land) -> None:
        grow = pad_mask_expansion(design, part, land)
        hw, hh = land.size_x_mm / 2, land.size_y_mm / 2
        r = _corner_radius(hw, hh, land.shape, land.roundrect_rratio)
        # KiCad never shrinks an opening past nothing. Grown, every corner
        # rounds by the growth: kicad-cli plots a rect pad grown by 0.1 as
        # a RoundRect aperture of radius 0.1, and adds 0.1 to a roundrect's.
        grow = max(grow, -min(hw, hh))
        self.part, self.land = part, land
        self.cx, self.cy = absolute_pad_center(part, land)
        self.hw, self.hh, self.r = hw + grow, hh + grow, max(r + grow, 0.0)
        self.grow = grow
        bw, bh = box_half_extents(land)
        reach = max(math.hypot(self.hw, self.hh), math.hypot(bw, bh) + max(grow, 0.0))
        self.box = (self.cx - reach, self.cy - reach, self.cx + reach, self.cy + reach)
        self.what = f"pad {part.ref}:{land.number}"

    def distance(self, x: float, y: float) -> tuple[float, tuple[float, float]]:
        dx, dy = in_pad_frame(self.land, x - self.cx, y - self.cy)
        d = _distance_to_box(dx, dy, self.hw, self.hh, self.r)
        # A negative margin is not taken off a point already on the copper:
        # that can only make the opening look nearer, never further.
        drawn = max(_distance_to_drawn(dx, dy, self.land) - self.grow, 0.0)
        return min(d, drawn), (self.cx, self.cy)


def _to_segment(
    x: float, y: float, a: tuple[float, float], b: tuple[float, float]
) -> tuple[float, tuple[float, float]]:
    (ax, ay), (bx, by) = a, b
    vx, vy = bx - ax, by - ay
    length2 = vx * vx + vy * vy
    t = (
        0.0
        if length2 == 0
        else max(0.0, min(1.0, ((x - ax) * vx + (y - ay) * vy) / length2))
    )
    px, py = ax + t * vx, ay + t * vy
    return math.hypot(x - px, y - py), (px, py)


class _Shape:
    """An opening drawn on a mask layer: a stroke of some width along a
    line, and the area inside it when filled."""

    def __init__(
        self,
        points: tuple[tuple[float, float], ...],
        width: float,
        filled: bool,
        what: str,
    ) -> None:
        self.points, self.half, self.what = points, width / 2, what
        self.filled = filled and len(points) >= 3
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        h = self.half
        self.box = (min(xs) - h, min(ys) - h, max(xs) + h, max(ys) + h)

    def distance(self, x: float, y: float) -> tuple[float, tuple[float, float]]:
        if self.filled and _point_in_ring(x, y, self.points):
            return 0.0, (x, y)
        pts = self.points
        if len(pts) == 1:
            best = (math.hypot(x - pts[0][0], y - pts[0][1]), pts[0])
        else:
            best = min(
                (_to_segment(x, y, a, b) for a, b in itertools.pairwise(pts)),
                key=lambda hit: hit[0],
            )
        if self.filled:
            # The ring's closing edge, for a polygon the file left open.
            best = min(best, _to_segment(x, y, pts[-1], pts[0]), key=lambda h: h[0])
        return max(best[0] - self.half, 0.0), best[1]


class _Disc:
    """An untented via's opening: its pad grown by the board's expansion."""

    def __init__(self, via: Via, grow: float) -> None:
        self.via = via
        self.r = max((via.size_mm or via.drill_mm) / 2 + grow, 0.0)
        self.box = (
            via.x_mm - self.r,
            via.y_mm - self.r,
            via.x_mm + self.r,
            via.y_mm + self.r,
        )
        self.what = f"the untented via at ({via.x_mm:g}, {via.y_mm:g})"

    def distance(self, x: float, y: float) -> tuple[float, tuple[float, float]]:
        d = math.hypot(x - self.via.x_mm, y - self.via.y_mm)
        return max(d - self.r, 0.0), (self.via.x_mm, self.via.y_mm)


def _openings(design: Design, face: str) -> list[_Pad | _Shape | _Disc]:
    """Every solder mask opening on `face`: pads' apertures, shapes drawn
    or zones filled on the mask layer, and the vias left untented there."""
    layer = f"{face}.Mask"
    out: list[_Pad | _Shape | _Disc] = []
    for part in design.parts.values():
        out += [
            _Pad(design, part, land) for land in part.lands if _opens_mask(land, face)
        ]
    for g in design.graphics:
        if g.layer == layer and g.points:
            what = f"mask graphic on {layer}" + (f" in {g.ref}" if g.ref else "")
            out.append(_Shape(g.points, g.width_mm, g.filled, what))
    for z in design.zones:
        if z.layer == layer and z.points:
            out.append(_Shape(z.points, 0.0, True, f"mask zone on {layer}"))
    out += [
        _Disc(v, design.mask_expansion_mm)
        for v in design.vias
        if _reaches(v, face) and not via_tented(design, v, face)
    ]
    return out


def _box_distance(x: float, y: float, box: tuple[float, float, float, float]) -> float:
    x0, y0, x1, y1 = box
    return math.hypot(max(x0 - x, 0.0, x - x1), max(y0 - y, 0.0, y - y1))


def mask_webs(design: Design) -> list[MaskWeb]:
    """For each via tented on a face it comes out on, the mask between its
    drill rim and the nearest opening on that face. A face where the via is
    not tented is out of scope: it is an opening itself. The pads it sits
    on or reaches are left out, since PCB-VIAPAD's via-in-pad check owns
    those."""
    out = []
    for face in FACES:
        openings = _openings(design, face)
        for via in design.vias:
            if not _reaches(via, face) or not via_tented(design, via, face):
                continue
            best: tuple[float, _Pad | _Shape | _Disc, tuple[float, float]] | None = None
            for opening in openings:
                if isinstance(opening, _Disc) and opening.via is via:
                    continue
                if (
                    best is not None
                    and _box_distance(via.x_mm, via.y_mm, opening.box) >= best[0]
                ):
                    continue
                if isinstance(opening, _Pad) and _on_or_touching(
                    via, opening.part, opening.land
                ):
                    continue
                d, at = opening.distance(via.x_mm, via.y_mm)
                if best is None or d < best[0]:
                    best = (d, opening, at)
            if best is None:
                out.append(MaskWeb(via, face, None))
                continue
            d, opening, at = best
            out.append(
                MaskWeb(
                    via,
                    face,
                    d - via.drill_mm / 2,
                    opening.what,
                    at,
                )
            )
    return out
