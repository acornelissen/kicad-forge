"""PCB-VIAPAD: via-in-pad must declare plugging and capping.

Origin: vias sat inside SMD pads on the L45, TENTED, which
sounds like protection and is the wrong kind. Tenting covers a via with
solder mask, but a via inside an SMD pad's mask aperture has no mask
over it at all - a blind hole under the paste print, sealed on the far
side, open on the near one. Paste wicks into the barrel, taking flux
volatiles with it; measured against a 100um stencil print, some via
barrels swallowed over 100% of the paste volume the pad was meant to
print.

KiCad's own file format already has a place to declare the fix:
(setup (plugging ...) (capping ...)), the same setup block copper_finish
sits beside. This checks that a board with vias in SMD pads has declared
it - not that the fab order actually selected it, which is a separate,
manual step (declare_l45_via_protection.py's own reminder: declaring it
does not order it).

A via beside a pad can do the same. dyad.ink main (2026-10-04) kept each
hole 0.05 mm clear of its pad, so the 0.4 mm rings lapped onto C8 and
C26: the pad's aperture opened onto the ring and left the hole under a
sliver of mask narrower than the fab's registration. A ring that reaches
an SMD pad needs the same declaration as a via inside one.
"""

from __future__ import annotations

from kforge.gates.base import Context, Finding, finish, na
from kforge.model.vias import vias_in_pads, vias_touching_pads


class PcbViapad:
    id = "PCB-VIAPAD"
    what = "a via inside a pad has its plugging and capping declared"
    stages = frozenset({"layout", "fab"})
    origin = "L45: vias sat inside SMD pads, tented (wrong kind of protection)"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        design = ctx.load_pcb()
        hits = vias_in_pads(design)
        rings = vias_touching_pads(design)
        if not hits and not rings:
            return na(self, "no via sits inside or reaches an SMD pad")

        findings = []
        if not design.via_protection_declared:
            # One finding for each pad, so accepting a via in one pad does
            # not accept the next via dropped into another.
            for ref, num in hits:
                findings.append(
                    Finding(
                        key=f"protection:{ref}:{num}",
                        detail=(
                            f"a via sits inside {ref} pad {num}, but "
                            "(setup (plugging ...) (capping ...)) is not "
                            "declared - tenting alone leaves the pad-side "
                            "mask aperture open"
                        ),
                    )
                )
            for ref, num in rings:
                findings.append(
                    Finding(
                        key=f"ring:{ref}:{num}",
                        detail=(
                            f"a via's ring reaches {ref} pad {num} on a tented "
                            "build - the pad's mask aperture opens onto the "
                            "ring; move the via until its ring clears the pad "
                            "(kforge board fixvias)"
                        ),
                    )
                )

        return finish(
            self,
            ctx,
            findings,
            f"{len(hits)} via(s) inside an SMD pad, {len(rings)} ring(s) reaching one",
        )
