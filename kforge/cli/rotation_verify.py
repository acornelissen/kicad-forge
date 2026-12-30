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
from dataclasses import dataclass, replace

from kforge import ForgeError
from kforge.model import Design, Part
from kforge.model.rotation_match import (
    RotationMatch,
    best_fit_rotation,
    board_pads_for_matching,
    drilled_boxes,
    fact_pads,
    land_boxes,
    land_size_conflict,
    marked_pad,
    missed_holes,
    origin_by_extent,
    origin_offset,
    pair_pads,
    renamed,
    solder_lands,
    turned_fit,
    unpaired_pads,
)
from kforge.source.easyeda import Fetch, component_footprint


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
    # The same origin found from the midpoint of the pads' extent instead of
    # their average. Where the two differ by more than ORIGIN_AGREE_MM, the
    # origin is not known and is not recorded without one given by hand.
    origin_by_extent: tuple[float, float] = (0.0, 0.0)
    # The part's pads, (number, x, y) in its footprint's frame with y up:
    # what a recorded fact keeps so it is not trusted on another drawing.
    pads: tuple[tuple[str, float, float], ...] = ()
    # For a two-pad part whose dots say the pads' angle is wrong: the angle
    # that puts EasyEDA's dot on KiCad's. None otherwise.
    marks_deg: int | None = None
    # The angle at which every pad lands, when the pads left out of the fit
    # by number land on nothing at the angle that gave. None otherwise.
    turned_deg: int | None = None
    # "polarity role" when the pads were paired by the anode and cathode
    # both symbols name, "pad number" otherwise; `pairing` says which pad
    # took which when paired by role.
    paired_by: str = "pad number"
    pairing: str = ""
    # Set when the refusal says the part does not fit this footprint at any
    # angle (the paired lands disagree, or the polarity roles cannot be
    # fitted) rather than that the measurement was poor: the reason a
    # recorded fact keeps, with the sizes and pin names it rests on.
    incompatible: str = ""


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


def _unique_sizes(
    half: dict[str, tuple[float, float]], numbers: list[str]
) -> dict[str, tuple[float, float]]:
    """Full sizes for the pad numbers that only one pad carries: where
    several share a number, which of them pairs with which is not known."""
    return {
        n: (2 * hx, 2 * hy) for n, (hx, hy) in half.items() if numbers.count(n) == 1
    }


def pin_names(part: Part) -> dict[str, str]:
    """Each pad number's pin name as the board's symbol gives it."""
    names: dict[str, str] = {}
    for land in part.lands:
        name = land.pin_function.strip()
        if name and name != "~":
            names.setdefault(land.number, name)
    return names


def _describe_pads(sizes: list[tuple[str, float, float]], names: dict[str, str]) -> str:
    return "; ".join(
        f"pad {n}, {w:.2f} x {h:.2f} mm" + (f", pin '{names[n]}'" if n in names else "")
        for n, w, h in sorted(sizes)
    )


def _local(part: Part) -> tuple[tuple[str, float, float], ...]:
    """A part's pads in its footprint's own frame, Y-up, as EasyEDA's are.
    A back-side part's lands are stored mirrored; board_pads_for_matching
    already undoes that for the fit, and the same frame serves here."""
    return board_pads_for_matching(part)


def _name_pads(
    whose: str, pads: tuple[tuple[str, float, float], ...], unnumbered="unnumbered pad"
) -> str:
    return ", ".join(
        f"{whose} {f'pad {n}' if n else unnumbered} at ({x:.2f}, {y:.2f})"
        for n, x, y in pads[:4]
    ) + (f" and {len(pads) - 4} more" if len(pads) > 4 else "")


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

    solder = solder_lands(part)
    kicad_pads = _local(solder)
    easyeda = component_footprint(part.lcsc, fetch=fetch)
    kicad_names = pin_names(part)
    easyeda_names = dict(easyeda.pin_names)
    pairing = pair_pads(
        kicad_names, easyeda_names, frozenset(n for n, _, _ in easyeda.pads)
    )
    paired_by = "polarity role" if pairing.by_role else "pad number"
    described = ", ".join(
        f"EasyEDA's pad {e} ({easyeda_names.get(e, '')}) with KiCad's pad "
        f"{k} ({kicad_names.get(k, '')})"
        for e, k in sorted(pairing.renames.items())
    )
    easyeda_pads = renamed(easyeda.pads, pairing.renames)
    incompatible = ""
    kicad_sizes = [
        (n, 2 * hx, 2 * hy) for n, (hx, hy) in sorted(pad_half_sizes(part).items())
    ]
    seen = (
        f"EasyEDA's footprint and symbol ({part.lcsc}): "
        f"{_describe_pads(list(easyeda.sizes), easyeda_names)}; "
        f"KiCad's {part.footprint or 'footprint'}: "
        f"{_describe_pads(kicad_sizes, kicad_names)}."
    )
    if pairing.refusal is not None:
        match = RotationMatch(None, None, None, 0, pairing.refusal)
        incompatible = f"{pairing.refusal.removeprefix('POLARITY: ')}. {seen}"
    else:
        match = best_fit_rotation(kicad_pads, easyeda_pads, pad_half_sizes(solder))

    # Centres alone cannot tell which end of a two-pad part is which: C49435764's large pad is its anode and LED_PLCC_2835's is its
    # cathode, and by role the centres fit at 0 all the same. The pads'
    # sizes can, so a pairing whose lands disagree has no angle.
    if match.correction_deg is not None:
        sized = renamed(easyeda.sizes, pairing.renames)
        numbers = [n for n, _, _ in sized]
        conflict = land_size_conflict(
            _unique_sizes(
                pad_half_sizes(solder), [land.number for land in solder.lands]
            ),
            {n: (w, h) for n, w, h in sized if numbers.count(n) == 1},
            match.correction_deg,
        )
        if conflict is not None:
            incompatible = (
                f"{seen} Paired by {paired_by}, the pads' centres fit at "
                f"{match.correction_deg}, but the lands disagree: {conflict}."
            )
            match = replace(
                match,
                correction_deg=None,
                note=(
                    f"the footprint does not fit the part: paired by "
                    f"{paired_by}, the pads' centres fit at "
                    f"{match.correction_deg}, but the lands disagree: {conflict}. "
                    "Check the datasheet's land pattern; the part needs a "
                    "footprint drawn for it"
                ),
            )

    # A pad only one side numbers took no part in the fit, nor did a hole,
    # and either may say the fit is the wrong way round: see unpaired_pads
    # and missed_holes.
    turned_deg = None
    if match.correction_deg is not None:
        boxes = land_boxes(solder)
        own_number = {k: e for e, k in pairing.renames.items()}
        left = unpaired_pads(boxes, easyeda_pads, match.correction_deg)
        drilled = drilled_boxes(part)
        holes = tuple(("", x, y) for x, y in easyeda.holes)
        missed = missed_holes(boxes, easyeda_pads, match.correction_deg, drilled, holes)
        if left.kicad or left.easyeda or missed:
            theirs_left = tuple(
                (own_number.get(n, n), x, y) for n, x, y in left.easyeda
            )
            named = "; ".join(
                text
                for text in (
                    _name_pads("EasyEDA's", theirs_left),
                    _name_pads("KiCad's", left.kicad),
                    _name_pads("EasyEDA's", missed, "hole"),
                )
                if text
            )
            note = (
                f"UNPAIRED PADS: the pads fit at {match.correction_deg} by "
                f"{paired_by.removeprefix('pad ')}, but these meet nothing "
                f"on the other footprint there: {named} mm. "
            )
            # Turning a part paired by polarity would reverse it.
            turned = (
                None
                if pairing.by_role
                else turned_fit(
                    boxes, easyeda_pads, match.correction_deg, drilled, holes
                )
            )
            if turned is None:
                note += (
                    "Compare the two drawings, and record the angle by hand once "
                    "it is known"
                )
            else:
                turned_deg, swaps = turned
                pairs = sorted({tuple(sorted(s)) for s in swaps})
                places = ", ".join(f"{a} and {b}" for a, b in pairs)
                note += f"At {turned_deg} every one lands" + (
                    f", with pads {places} changing places. If the part does not "
                    f"mind that (a switch's two terminals), {turned_deg} is the "
                    "angle: check it and record it by hand"
                    if places
                    else ": check it and record it by hand"
                )
            match = replace(match, correction_deg=None, note=note)

    # On a part with two pads, nothing in their shape says which end is
    # which: the fit at 0 against 180 rests on pad numbers alone, and the
    # libraries do not always number the marked end alike. MRBP v3's L1
    # fitted cleanly at 0 and JLCPCB's preview showed it backwards. So
    # where both footprints draw a dot and they mark different pads, the
    # pads' angle is not given.
    marks_deg = None
    if match.correction_deg is not None:
        own = marked_pad(
            tuple((land.number, land.x_mm, land.y_mm) for land in part.lands),
            part.marks,
        )
        theirs = marked_pad(easyeda_pads, easyeda.dots)
        original = {k: e for e, k in pairing.renames.items()}
        paired = f" (paired with KiCad's {theirs})" if theirs in original else ""
        if own and theirs and own != theirs:
            marks_deg = (match.correction_deg + 180) % 360
            match = replace(
                match,
                correction_deg=None,
                note=(
                    f"POLARITY: the pads fit at {match.correction_deg} by "
                    f"{paired_by.removeprefix('pad ')}, but EasyEDA's dot is by its pad "
                    f"{original.get(theirs, theirs)}{paired}, KiCad's by pad "
                    f"{own}. {marks_deg} puts the two dots "
                    "together. Check which end the datasheet marks, and "
                    "record the angle by hand"
                ),
            )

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
        pads=fact_pads(part),
        origin=(
            origin_offset(kicad_pads, easyeda_pads, match.correction_deg)
            if match.correction_deg is not None
            else (0.0, 0.0)
        ),
        origin_by_extent=(
            origin_by_extent(kicad_pads, easyeda_pads, match.correction_deg)
            if match.correction_deg is not None
            else (0.0, 0.0)
        ),
        marks_deg=marks_deg,
        turned_deg=turned_deg,
        paired_by=paired_by,
        pairing=described,
        incompatible=incompatible if match.correction_deg is None else "",
    )
