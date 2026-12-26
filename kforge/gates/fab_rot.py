"""FAB-ROT: every placed, in-BOM part must have a MEASURED rotation fact.

Origin: two SOT-23-6 parts, C205990 and C58756, need pick-and-place
rotations ninety degrees apart. A rotation table keyed on package name
cannot be right about both - so this gate requires a rotation fact keyed
on LCSC number for every part that is actually placed (has lands) and
actually built (in_bom), unless the part is on one of KiCad's own
two-terminal non-polar chip footprints, which are drawn the way EasyEDA
draws them. The same name in a project library is not exempt: nobody has
checked which way round that one is drawn.

A rotation fact is the correction from KiCad's angle to EasyEDA's library
footprint, which only JLCPCB places from. A board whose kforge.toml names
another house (PCBWay places against the board's own footprints, at KiCad's
own angle) gets NA rather than findings for facts it will never use.

A fact holds only on the footprint it was measured on, angle and origin
both: C189624 measures 270 on KiCad's stock LGA-12 and 0 on a footprint
made from EasyEDA's drawing. A part moved to another footprint fails here,
as kforge board fab refuses it (dyad.ink's Q1, 2026-10-03, passed this gate
and was then refused). So does a polarised part whose fact has no origin at
all: board fab will not guess where EasyEDA's origin sits. The gate and the
package ask kforge.facts.resolve_placement the same question, so they
cannot disagree again.

A fact can also say a part does not fit its footprint at any angle
(C49435764, whose large pad is the anode, on LED_PLCC_2835, whose large pad
is the cathode). Such a part fails here with the fact's reason.
"""

from __future__ import annotations

import shlex

from kforge import ForgeError
from kforge.facts import (
    fact_conflicts,
    load_fab_profile,
    load_nonpolar,
    load_rotations,
    resolve_placement,
    rotation_coverage,
)
from kforge.gates.base import Context, Finding, finish, na
from kforge.model.rotation_match import fact_pads


def _overlay_findings(ctx, kind: str) -> list[Finding]:
    """Repo-local facts that shadow or duplicate a shipped one, as findings.

    Deliberately findings rather than a log line: a local fact overriding
    kforge's own is a decision, and every other decision in kforge lands in the
    same output where it can be accepted with a reason. A log line is the one
    channel nobody has to answer for.
    """
    return [
        Finding(key=f"fact:{c.key}", detail=c.detail)
        for c in fact_conflicts(ctx.repo)
        if c.kind == kind
    ]


# Why a part that has a fact still cannot be placed by it, by
# kforge.facts.Placement status.
_REFUSALS = {
    "elsewhere": (
        "{lcsc}'s rotation fact was measured on {measured_on}, but {ref} is on "
        "{on}. A fact holds only on the footprint it was measured on: another "
        "one may be drawn a quarter turn round."
    ),
    "redrawn": (
        "{lcsc}'s rotation fact was measured on a footprint called "
        "{measured_on} whose pads sit elsewhere than {ref}'s: the name is the "
        "same and it is drawn differently."
    ),
    "no_origin": (
        "{lcsc}'s rotation fact has no measured origin: JLCPCB places "
        "EasyEDA's footprint origin, and kforge board fab will not guess where "
        "it sits."
    ),
    "unknown_land": (
        "{lcsc}'s rotation fact does not say which footprint it was measured "
        "on, so it cannot be trusted on {on}."
    ),
}


class FabRot:
    id = "FAB-ROT"
    what = "every part to be placed has a measured rotation for the placement file"
    stages = frozenset({"fab"})
    origin = "the SOT-23-6 pair ninety degrees apart: C205990 vs C58756"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        house = ctx.board_config().get("fab")
        try:
            vendor = load_fab_profile(house).name if house else "JLCPCB"
        except ForgeError:
            vendor = "JLCPCB"  # FAB-DFM reports the unknown house
        if vendor != "JLCPCB":
            return na(
                self,
                f"{vendor} places the board's own footprints at KiCad's angle; "
                "rotation facts correct to EasyEDA's library, which only "
                "JLCPCB uses",
            )

        design = ctx.load_pcb()
        covered, missing = rotation_coverage(design, ctx.repo)

        findings = []
        for ref in missing:
            part = design.parts[ref]
            if not part.lcsc:
                detail = "no LCSC number; rotation facts key on LCSC"
            else:
                side_note = (
                    " This part is on the back, where its pads are stored "
                    "mirrored: a pipeline that doesn't un-mirror them reports "
                    "a large residual at every angle, which reads as 'wrong "
                    "part' rather than 'wrong tool'. kforge facts "
                    "verify-rotation handles it."
                    if part.side == "B"
                    else ""
                )
                detail = (
                    f"{part.lcsc} ({part.footprint}) has no measured rotation. "
                    "Measure and record it: kforge facts verify-rotation "
                    f"{shlex.quote(ref)} --record.{side_note}"
                )
            findings.append(Finding(key=ref, detail=detail))

        rotations = load_rotations(ctx.repo)
        nonpolar = load_nonpolar()
        for ref in covered:
            part = design.parts[ref]
            fact = rotations.on(part.lcsc, part.footprint)
            placed = resolve_placement(part.footprint, fact, nonpolar, fact_pads(part))
            if placed.status == "incompatible" and fact is not None:
                # Not a measurement to redo: the part's lands are not the
                # footprint's, and only another footprint places it.
                findings.append(
                    Finding(
                        key=ref,
                        detail=(
                            f"{part.lcsc} does not fit {part.footprint} at any "
                            f"angle: {fact.incompatible.rstrip('.')}. Put it on a footprint "
                            "drawn for it, or choose a part that fits this one."
                        ),
                    )
                )
                continue
            why = _REFUSALS.get(placed.status)
            if why is None or fact is None:  # a part with no fact is in `missing`
                continue
            findings.append(
                Finding(
                    key=ref,
                    detail=why.format(
                        lcsc=part.lcsc,
                        ref=ref,
                        on=part.footprint,
                        measured_on=fact.footprint,
                    )
                    + " Measure and record it: kforge facts verify-rotation "
                    f"{shlex.quote(ref)} --record.",
                )
            )

        findings += _overlay_findings(ctx, "rotation")

        checked = len(covered) + len(missing)
        return finish(self, ctx, findings, f"{checked} placed in-BOM parts checked")
