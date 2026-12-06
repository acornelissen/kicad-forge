"""FAB-ROT: every placed, in-BOM part must have a MEASURED rotation fact.

Origin: two SOT-23-6 parts, C205990 and C58756, need pick-and-place
rotations ninety degrees apart. A rotation table keyed on package name
cannot be right about both - so this gate requires a rotation fact keyed
on LCSC number for every part that is actually placed (has lands) and
actually built (in_bom), unless the part is a listed two-terminal
non-polar package where rotation cannot be wrong.

A rotation fact is the correction from KiCad's angle to EasyEDA's library
footprint, which only JLCPCB places from. A board whose kforge.toml names
another house (PCBWay places against the board's own footprints, at KiCad's
own angle) gets NA rather than findings for facts it will never use.

A fact's origin holds only on the footprint it was measured on: a part
moved to another footprint fails here, as kforge board fab refuses it
(Diptynch's Q1, 2026-10-03, passed this gate and was then refused). So
does a polarised part whose fact has no origin at all: board fab will not
guess where EasyEDA's origin sits.
"""

from __future__ import annotations

import shlex

from kforge import ForgeError
from kforge.facts import (
    fact_conflicts,
    load_fab_profile,
    load_nonpolar_prefixes,
    load_rotations,
    rotation_coverage,
)
from kforge.gates.base import Context, Finding, finish, na
from kforge.model import library_basename, same_land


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


class FabRot:
    id = "FAB-ROT"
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
                    f"Derive it: kforge facts verify-rotation {shlex.quote(ref)}, then: "
                    f"kforge facts add-rotation {part.lcsc} --rotation N "
                    f"--measured-by <tool> --residual R.{side_note}"
                )
            findings.append(Finding(key=ref, detail=detail))

        rotations = load_rotations(ctx.repo)
        nonpolar = load_nonpolar_prefixes()
        for ref in covered:
            part = design.parts[ref]
            fact = rotations.get(part.lcsc) if part.lcsc else None
            # A rotation holds on any land; an origin
            # only on the footprint it was measured on.
            measured_elsewhere = (
                fact is not None
                and fact.origin_dx_mm is not None
                and fact.footprint
                and not same_land(fact.footprint, part.footprint)
            )
            chip = library_basename(part.footprint).startswith(nonpolar)
            no_origin = (
                fact is not None
                and not chip
                and (fact.origin_dx_mm is None or fact.origin_dy_mm is None)
            )
            if no_origin:
                findings.append(
                    Finding(
                        key=ref,
                        detail=(
                            f"{part.lcsc}'s rotation fact has no measured origin: "
                            "JLCPCB places EasyEDA's footprint origin, and kforge "
                            "board fab will not guess where it sits. Measure: "
                            f"kforge facts verify-rotation {shlex.quote(ref)}, then kforge facts "
                            f"add-rotation {part.lcsc} with the --origin it prints."
                        ),
                    )
                )
            elif measured_elsewhere:
                findings.append(
                    Finding(
                        key=ref,
                        detail=(
                            f"{part.lcsc}'s origin was measured on "
                            f"{fact.footprint}, but {ref} is on {part.footprint}. "
                            f"Re-measure: kforge facts verify-rotation {shlex.quote(ref)}, then "
                            f"kforge facts add-rotation {part.lcsc} with what it "
                            "prints."
                        ),
                    )
                )

        findings += _overlay_findings(ctx, "rotation")

        checked = len(covered) + len(missing)
        return finish(self, ctx, findings, f"{checked} placed in-BOM parts checked")
