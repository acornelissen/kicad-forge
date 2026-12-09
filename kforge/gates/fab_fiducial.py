"""FAB-FIDUCIAL: a side that carries assembled SMD parts needs three fiducials.

Origin: dyad.ink Rev A, 2026-10-09. NextPCB's DFM flagged that the main board
and half-b had no fiducials, though main carries a 0.4 mm-pitch DSBGA; kforge
had passed both as shippable.

A placement machine finds each board by its fiducials. Three on a side let it
correct for position, rotation and stretch. A side with none is placed on
trust, which a fine-pitch part does not forgive.

A side needs them only if it carries a fitted SMD part (kforge.board.fab's
notion of fitted: in the BOM, not DNP, with pads). A side of through-hole
parts, or of parts nobody will place, needs none. A fiducial is a footprint
from KiCad's Fiducial library, one whose own name starts with "Fiducial", or
one whose reference starts with "FID"; it counts for the side it is on and
never as an assembled part.

A house that panelises the board and adds fiducials on the panel rails says
so in its fab profile (rail_fiducials = true); the board then needs none of
its own. No shipped profile says so yet, because none has a source for it.
"""

from __future__ import annotations

from kforge import ForgeError
from kforge.board.fab import fitted
from kforge.facts import load_fab_profile
from kforge.gates.base import Context, Finding, finish, na
from kforge.model import Part, library_basename

REQUIRED = 3
_SIDE = {"F": "front", "B": "back"}


def is_fiducial(part: Part) -> bool:
    fp = part.footprint or ""
    return (
        fp.startswith("Fiducial:")
        or library_basename(fp).startswith("Fiducial")
        or part.ref.startswith("FID")
    )


class FabFiducial:
    id = "FAB-FIDUCIAL"
    what = "each side with assembled SMD parts has three fiducials"
    stages = frozenset({"fab"})
    origin = (
        "dyad.ink Rev A: NextPCB's DFM found no fiducials on main or half-b, "
        "though main carries a 0.4 mm-pitch DSBGA"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()
        placed = {p.ref for p in fitted(design)}
        smd = {"F": 0, "B": 0}
        fiducials = {"F": 0, "B": 0}
        for p in design.parts.values():
            if p.side not in smd:
                continue
            if is_fiducial(p):
                fiducials[p.side] += 1
            elif p.ref in placed and any(land.pad_type == "smd" for land in p.lands):
                smd[p.side] += 1

        sides = [s for s in ("F", "B") if smd[s]]
        if not sides:
            return na(self, "no fitted SMD parts: nothing to assemble")

        house = ctx.board_config().get("fab")
        try:
            profile = load_fab_profile(house) if house else None
        except ForgeError:
            profile = None  # FAB-DFM reports the unknown house
        if profile is not None and profile.rail_fiducials:
            return na(
                self,
                f"{profile.name} adds fiducials on the panel rails for "
                "assembly, so the board needs none of its own",
            )

        findings = [
            Finding(
                key=f"fiducials:{s}",
                detail=(
                    f"the {_SIDE[s]} carries {smd[s]} fitted SMD part(s) and "
                    f"has {fiducials[s]} fiducial(s). Three per side let the "
                    "placement machine correct for position, rotation and "
                    "stretch. An order that needs none (JLCPCB's Economic "
                    "PCBA, or a panel with fiducials on its rails) records "
                    "that with --accept."
                ),
            )
            for s in sides
            if fiducials[s] < REQUIRED
        ]
        evidence = "; ".join(
            f"{_SIDE[s]}: {smd[s]} SMD part(s), {fiducials[s]} fiducial(s)"
            for s in sides
        )
        return finish(self, ctx, findings, evidence)
