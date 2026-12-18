"""PCB-BODY: every part's 3D body stays inside its courtyard.

A courtyard is the room a part claims on the board, and every placement
check trusts it: KiCad's courtyard DRC, kforge board place, FAB-PANEL.
Nothing compared it with the part itself. EasyEDA's FH34SRJ-24S courtyard
stopped 0.19 mm short of the connector's body on its contact side, and a
courtyard drawn by hand came out mirrored, because a model's Y runs opposite
to the footprint's (notes-parts.md).

The gate exports the board's STEP as `kforge board step` does, reads each
part's body box from it (kforge.board.step_bodies), and compares it with the
box round the part's courtyard, both in the board's frame. The STEP has
already applied each model's offset, rotation and side, so nothing here
re-derives them. A body may stand at most 0.01 mm past its courtyard.

Boxes, not outlines: a body that fills the notch of an L-shaped courtyard
passes. A part turned to an angle that is not a quarter turn has a box
larger than either its body or its courtyard, so it cannot be compared and
is a finding of its own.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from kforge import ForgeError
from kforge.board.models import fitted_with_models
from kforge.board.step import board_step, check_files, check_models
from kforge.board.step_bodies import Body, bodies
from kforge.gates.base import Context, Finding, finish, na, unchecked
from kforge.model.vias import absolute_point

# How far a body may stand past its courtyard: float noise only.
TOLERANCE_MM = 0.01

STEP_KEY = "step_text"  # ctx.extra(STEP_KEY): the board's STEP text, test seam


def _beyond(part, body: Body) -> dict[str, float]:
    """How far the body stands past the courtyard's box on each side, in
    the board's frame (y down, as the board file has it), for each side it
    does."""
    pts = [absolute_point(part, x, y) for line in part.courtyard for x, y in line]
    x0, x1 = min(x for x, _ in pts), max(x for x, _ in pts)
    y0, y1 = min(y for _, y in pts), max(y for _, y in pts)
    # The STEP's y runs up, the board's down.
    bx0, bx1 = body.box.lo[0], body.box.hi[0]
    by0, by1 = -body.box.hi[1], -body.box.lo[1]
    sides = {"left": x0 - bx0, "right": bx1 - x1, "top": y0 - by0, "bottom": by1 - y1}
    return {s: d for s, d in sides.items() if d > TOLERANCE_MM}


def body_findings(design, found: dict[str, Body]) -> tuple[int, list[Finding]]:
    """How many parts were compared, and a finding for each body outside its
    courtyard, each part with a body and no courtyard, and each part whose
    angle keeps the two from being compared."""
    checked, findings = 0, []
    for part in sorted(fitted_with_models(design), key=lambda p: p.ref):
        body = found.get(part.ref)
        if body is None:
            findings.append(
                Finding(
                    key=f"{part.ref}:no-body",
                    detail=(
                        f"{part.ref} has a 3D model and no body in the board's STEP: "
                        "check its model path resolves to a .step or .wrl beside one"
                    ),
                )
            )
            continue
        if not part.courtyard:
            findings.append(
                Finding(
                    key=f"{part.ref}:no-courtyard",
                    detail=f"{part.ref} draws no courtyard, so nothing claims room for its body",
                )
            )
            continue
        angle = (part.rotation_deg or 0.0) % 90
        if min(angle, 90 - angle) > 0.01:
            findings.append(
                Finding(
                    key=f"{part.ref}:angle",
                    detail=(
                        f"{part.ref} is placed at {part.rotation_deg:g} degrees, not a "
                        "quarter turn, so its body cannot be measured against its "
                        "courtyard: check it in the 3D viewer, and accept this"
                    ),
                )
            )
            continue
        checked += 1
        past = _beyond(part, body)
        if past:
            where = ", ".join(f"{d:.3f} mm on the {s}" for s, d in past.items())
            findings.append(
                Finding(
                    key=part.ref,
                    detail=(
                        f"{part.ref}{f' ({part.lcsc})' if part.lcsc else ''}: its 3D "
                        f"body stands past its courtyard by {where} (as seen on the "
                        "board). Grow the courtyard to cover the body, or fix the "
                        "model's offset or rotation if the body is what is wrong"
                    ),
                )
            )
    return checked, findings


class PcbBody:
    id = "PCB-BODY"
    what = "every part's 3D body stays inside its courtyard"
    stages = frozenset({"layout", "fab"})
    origin = (
        "EasyEDA's FH34SRJ-24S courtyard stopped 0.19 mm short of the "
        "connector's body on its contact side (dyad.ink, 2026-12-11)"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        design = ctx.load_pcb()
        if not fitted_with_models(design):
            return na(self, "no fitted part has a 3D model")
        text = ctx.extra(STEP_KEY)
        if text is None:
            try:
                check_models(design)
                check_files(design, Path(ctx.pcb).resolve().parent)
                with tempfile.TemporaryDirectory() as td:
                    text = board_step(Path(ctx.pcb).resolve(), Path(td) / "board.step")
            except ForgeError as e:
                return unchecked(self, f"the board's STEP could not be made: {e}")
        try:
            found = bodies(text)
        except ForgeError as e:
            return unchecked(self, f"the board's STEP could not be read: {e}")
        checked, findings = body_findings(design, found)
        return finish(
            self,
            ctx,
            findings,
            f"{checked} part body(ies) measured against their courtyards, "
            f"{TOLERANCE_MM:g} mm allowed",
        )
