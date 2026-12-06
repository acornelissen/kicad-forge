"""kforge facts verify-rotation: does a part's recorded RotationFact agree
with what EasyEDA's own footprint actually measures. A standalone, opt-in
command - not part of `kforge gate`'s default run, deliberately: EasyEDA's
endpoint rate-limits to roughly 15-20 requests before serving 403, and
there's no generic way to know which parts are worth checking on every
gate run, the same call already made for `kforge ampacity check`. See
kforge.model.rotation_match for the matching primitive underneath.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from kforge import ForgeError
from kforge.model import Design, Part
from kforge.model.rotation_match import RotationMatch, best_fit_rotation, origin_offset
from kforge.source.easyeda import Fetch, component_pads


@dataclass(frozen=True)
class RotationVerification:
    ref: str
    lcsc: str
    footprint: str | None
    match: RotationMatch
    existing_rotation: int | None
    agrees: bool | None
    other_footprints: tuple[tuple[str, int], ...] = ()
    origin: tuple[float, float] = (0.0, 0.0)  # EasyEDA's origin in the footprint


def board_pads_for_matching(part: Part) -> tuple[tuple[str, float, float], ...]:
    """A placed part's pads in the canonical Y-up frame the matcher and
    EasyEDA both use.

    Two corrections, not one. KiCad's file frame is Y-down, so a front-side
    part flips once. A part on B.Cu is stored mirrored in Y against the
    library's own footprint as well - KiCad's
    PinHeader_1x07_P1.27mm_Vertical_SMD_Pin1Left puts pad 1 at (-1.5, -3.81)
    and the ICARUS coupon's back-side J1 stores (-1.5, +3.81) - so that second
    reflection cancels the first.

    Getting this wrong is not a small error, and it does not look like one: no
    rotation undoes a reflection, so every candidate angle fits badly and the
    part reads as "not the same part". ICARUS saw a flat ~4.97mm residual at
    all four angles on a 61-pad QFN that was in fact correct to 4.9um.
    """
    if part.side == "B":
        return tuple((land.number, land.x_mm, land.y_mm) for land in part.lands)
    return tuple((land.number, land.x_mm, -land.y_mm) for land in part.lands)


def pad_half_sizes(part: Part) -> dict[str, tuple[float, float]]:
    """Each pad number's half size (x, y) in the footprint's own frame, the
    frame board_pads_for_matching gives its centres in. A pad turned within
    its footprint is measured by its bounding box; where several pads share
    a number, the smallest is the one that has to be hit."""
    half: dict[str, tuple[float, float]] = {}
    for land in part.lands:
        t = math.radians(land.rotation_deg - (part.rotation_deg or 0.0))
        c, s = abs(math.cos(t)), abs(math.sin(t))
        hx = (c * land.size_x_mm + s * land.size_y_mm) / 2
        hy = (s * land.size_x_mm + c * land.size_y_mm) / 2
        if land.number in half:
            hx, hy = min(hx, half[land.number][0]), min(hy, half[land.number][1])
        half[land.number] = (hx, hy)
    return half


def _local(part: Part) -> tuple[tuple[str, float, float], ...]:
    """A part's pads in its footprint's own frame, Y-up, as EasyEDA's are.
    A back-side part's lands are stored mirrored; board_pads_for_matching
    already undoes that for the fit, and the same frame serves here."""
    return board_pads_for_matching(part)


def other_footprints_sharing_lcsc(
    design: Design, part: Part
) -> tuple[tuple[str, int], ...]:
    """Other footprints, and how many parts sit on each, that carry this
    part's LCSC number.

    A rotation fact keys on LCSC, which is right for the rotation - that's
    a property of the part. residual_mm is not: it measures how well ONE
    footprint matches EasyEDA's, and the same LCSC can sit on several
    lands on the same board (the ICARUS coupon's C965789 deliberately does,
    to compare a datasheet land against an IPC one). Naming the other
    footprints here is what tells two people staring at two different
    residuals for the "same part" that they're not disagreeing."""
    counts: dict[str, int] = {}
    for other in design.parts.values():
        if other.lcsc == part.lcsc and other.footprint != part.footprint:
            counts[other.footprint or ""] = counts.get(other.footprint or "", 0) + 1
    return tuple(sorted(counts.items()))


def run_verify_rotation(
    design: Design,
    ref: str,
    *,
    fetch: Fetch | None = None,
    existing_rotation: int | None = None,
) -> RotationVerification:
    part = design.parts.get(ref)
    if part is None:
        raise ForgeError(f"no part {ref!r} on this board")
    if not part.lcsc:
        raise ForgeError(f"{ref} has no LCSC number; rotation facts key on LCSC")

    kicad_pads = board_pads_for_matching(part)
    easyeda_pads = component_pads(part.lcsc, fetch=fetch)
    match = best_fit_rotation(kicad_pads, easyeda_pads, pad_half_sizes(part))

    agrees = (
        None
        if existing_rotation is None or match.correction_deg is None
        else match.correction_deg == existing_rotation
    )
    return RotationVerification(
        ref=ref,
        lcsc=part.lcsc,
        footprint=part.footprint,
        match=match,
        existing_rotation=existing_rotation,
        agrees=agrees,
        other_footprints=other_footprints_sharing_lcsc(design, part),
        origin=(
            origin_offset(_local(part), easyeda_pads, match.correction_deg)
            if match.correction_deg is not None
            else (0.0, 0.0)
        ),
    )
