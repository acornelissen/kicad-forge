"""PCB-CPL: a part excluded from the BOM must also be excluded from the
position-file (CPL/pick-and-place) export, or a fab house places it
anyway. And the reverse: a fitted part in the BOM must be in the position
file, or it is bought and never placed (board sync
left exactly that behind when a do-not-populate mark was cleared).

Origin: 2026-08-16 field report - JLCPCB places whatever the CPL lists,
regardless of what the BOM says. KiCad tracks these as two entirely
separate footprint attributes: `exclude_from_bom` and
`exclude_from_pos_files`. Marking a mechanical/board-only part (fiducial,
mounting hole, test point) out of the BOM without also marking it out of
the position file means it's still in in the CPL - unordered (correctly,
via the BOM exclusion) but physically placed anyway.

ICARUS's own jlc_format.py catches a downstream symptom of this
(cross-checking exported BOM/CPL designator sets after export), but the
root attribute pair is checkable straight from the board file, before any
export happens.
"""

from __future__ import annotations

from kforge.gates.base import Context, Finding, finish, na


class PcbCpl:
    id = "PCB-CPL"
    what = "the parts in the BOM and the parts in the placement file are the same parts"
    stages = frozenset({"layout", "fab"})
    origin = (
        "2026-08-16: exclude_from_bom and exclude_from_pos_files are "
        "separate attributes - a board-only part missing the second one "
        "still gets physically placed by a CPL export"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()

        findings = [
            Finding(
                key=ref,
                detail=(
                    "excluded from BOM but not from the position file "
                    "(exclude_from_pos_files) - a CPL export still places it"
                ),
            )
            for ref, p in design.parts.items()
            if not p.in_bom and not p.exclude_from_pos
        ]
        # The pair has a second way to disagree: bought, but never placed.
        # A DNP part is meant to be out of the position file; one that is
        # soldered by hand is a choice to accept, with the reason.
        findings += [
            Finding(
                key=ref,
                detail=(
                    "in the BOM and fitted, but excluded from the position "
                    "file - the house buys it and nothing places it"
                ),
            )
            for ref, p in design.parts.items()
            if p.in_bom and not p.dnp and p.exclude_from_pos
        ]

        return finish(self, ctx, findings, f"{len(design.parts)} part(s) checked")
