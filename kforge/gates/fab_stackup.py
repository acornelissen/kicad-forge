"""FAB-STACKUP: a board must declare a real copper finish, and if the repo
declares an expected layer count or thickness, the real board must match.

Origin: IDEN45's declare_l45_stackup.py - no (stackup ...) block meant the
gerber job file said "Finish None," and a fab reading that picks for you.
Same shape as FAB-LAYERS: an unstated default silently becomes the shipped
artifact.

Layer-count/thickness checking is opt-in (kforge.toml's [board.stackup]):
there's no way to infer what a board SHOULD be from the board itself, same
open question the ampacity gate hit - a board that never declares an
expectation gets no finding either way, not a guess.
"""

from __future__ import annotations

import math

from kforge.gates.base import Context, Finding, finish, na

_THICKNESS_TOLERANCE_MM = 0.05


class FabStackup:
    id = "FAB-STACKUP"
    what = "the board declares its copper finish, and has the layers and thickness the repo says"
    stages = frozenset({"fab"})
    origin = "IDEN45: no stackup block meant the job file said 'Finish None'"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()
        stackup = design.stackup
        expected = ctx.board_config().get("stackup", {})

        findings = []
        if not stackup.copper_finish or stackup.copper_finish.strip() == "None":
            findings.append(
                Finding(
                    key="copper_finish",
                    detail=(
                        "no declared copper finish; kicad-cli's job file "
                        "will read 'Finish None' and a fab reading that "
                        "picks for you"
                    ),
                )
            )

        exp_layers = expected.get("layers")
        real_layers = len(stackup.copper_layers)
        if exp_layers is not None and real_layers != exp_layers:
            findings.append(
                Finding(
                    key="layers",
                    detail=(
                        f"kforge.toml declares {exp_layers} copper layer(s), "
                        f"board has {real_layers}"
                    ),
                )
            )

        exp_thickness = expected.get("thickness_mm")
        real_thickness = stackup.board_thickness_mm
        if exp_thickness is not None and (
            real_thickness is None
            or not math.isclose(
                real_thickness, exp_thickness, abs_tol=_THICKNESS_TOLERANCE_MM
            )
        ):
            findings.append(
                Finding(
                    key="thickness",
                    detail=(
                        f"kforge.toml declares {exp_thickness}mm board "
                        f"thickness, board reports {real_thickness!r}mm"
                    ),
                )
            )

        return finish(
            self,
            ctx,
            findings,
            f"copper finish: {stackup.copper_finish!r}, "
            f"{real_layers} layer(s), {stackup.board_thickness_mm!r}mm thick",
        )
