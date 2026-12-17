"""PCB-OUTLINE: nothing built outside the board profile.

Origin: drop_t45_stray_holes.py - four mounting holes sat 37-53mm below
the board profile and still reached the shipped fab package: drill file,
copper flashes, silkscreen, all outside the outline, all invisible to
DRC. No gate checked geometry containment against the board outline at
all. This checks every footprint (not just in-BOM parts - the stray
holes were exclude_from_bom) against the outline's bounding box; see
kforge.model.BoardOutline for why a bounding box, not the exact polygon.
"""

from __future__ import annotations

from kforge.gates.base import Context, Finding, finish, na


class PcbOutline:
    id = "PCB-OUTLINE"
    what = "nothing is built outside the board outline"
    stages = frozenset({"layout", "fab"})
    origin = "T45: four mounting holes sat 37-53mm outside the board profile"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()
        outline = design.outline
        if outline is None:
            if not design.parts:
                return na(self, "no Edge.Cuts geometry and no parts")
            # Parts and no outline: where they sit cannot be checked, and no
            # house can cut the board. Not "does not apply".
            return finish(
                self,
                ctx,
                [
                    Finding(
                        key="outline",
                        detail=(
                            f"the board has {len(design.parts)} part(s) and no "
                            "Edge.Cuts geometry, on the board or in a footprint: "
                            "draw the board outline"
                        ),
                    )
                ],
                f"{len(design.parts)} parts, no outline to check them against",
            )

        findings = []
        for part in design.parts.values():
            if not outline.contains(part.x_mm, part.y_mm):
                findings.append(
                    Finding(
                        key=part.ref,
                        detail=(
                            f"{part.ref} at ({part.x_mm:g}, {part.y_mm:g}) sits "
                            "outside the board outline's bounding box "
                            f"({outline.min_x_mm:g}, {outline.min_y_mm:g}) - "
                            f"({outline.max_x_mm:g}, {outline.max_y_mm:g})"
                        ),
                    )
                )

        return finish(
            self, ctx, findings, f"{len(design.parts)} parts checked against outline"
        )
