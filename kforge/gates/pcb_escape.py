"""PCB-ESCAPE: every SMD pad left to the router can reach a via or its net.

A pad walled in by other nets' copper can never be routed, whatever the
router or the pass count, and a router says so only as "no path" on every
pass. ICARUS Rev B's LED99 and LED100 cathodes were sealed on F.Cu by
another cathode's generated escape, and the router failed them for 120
passes on two runs, about five hours. A via lattice on a watch board's back
did the same to three 0.4 mm-pitch QFN pins.

For each SMD pad on a net of two or more pads that none of its net's
copper covers yet, the gate traces the free copper a track of the net's
class could reach from it (kforge.model.escape), keeping the class's
clearance from other nets and the board's copper-to-edge clearance from
the edge. The pad passes when that copper holds a spot where a via of the
net's class fits clear of other nets on every layer, or touches the net's
own copper. Sizes come from each net's class in the .kicad_pro, as the
router gets them, and the clearance rules of the .kicad_dru beside the
board stand in for a class's clearance where they match. A rule kforge
cannot read stops the gate: it could pass a pad that rule walls in.
"""

from __future__ import annotations

from kforge import ForgeError
from kforge.board import _net_classes
from kforge.gates.base import Context, Finding, finish, na, unchecked
from kforge.model.dru import load_rules
from kforge.model.escape import NetClass, walled_pads


class PcbEscape:
    id = "PCB-ESCAPE"
    what = "every SMD pad left to the router can reach a via site or its own net"
    stages = frozenset({"layout", "fab"})
    origin = (
        "ICARUS Rev B: a generated escape sealed two LED cathodes on F.Cu, and "
        "the router reported no path to them for 120 passes (2026-11-04)"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        design = ctx.load_pcb()
        nets = sorted(
            {land.net for p in design.parts.values() for land in p.lands if land.net}
        )
        if not nets:
            return na(self, "no pad is on a net")
        classes = _net_classes(ctx.pcb, nets)
        if classes is None:
            return unchecked(
                self,
                f"no {ctx.pcb.with_suffix('.kicad_pro').name} beside the board: the "
                "net classes give the track, clearance and via to check with",
            )
        sizes = {
            net: NetClass(
                track_mm=float(c.get("track_width", 0.2)),
                clearance_mm=float(c.get("clearance", 0.2)),
                via_mm=float(c.get("via_diameter", 0.6)),
                name=c.get("name", "Default"),
            )
            for net, c in zip(nets, classes, strict=True)
        }
        edge = float(design.rules.get("min_copper_edge_clearance", 0.0))
        try:
            rules = load_rules(ctx.pcb.with_suffix(".kicad_dru"))
        except ForgeError as e:
            return unchecked(self, str(e))
        checked, walled = walled_pads(design, sizes, edge, rules)
        if not checked:
            return na(self, "no SMD pad on a net of two or more pads")
        findings = []
        for w in walled:
            nc = sizes[w.net]
            findings.append(
                Finding(
                    key=f"{w.ref}:{w.pad}",
                    detail=(
                        f"{w.ref} pad {w.pad} ({w.net}) is walled in on {w.layer}: a "
                        f"{nc.track_mm:g} mm track at {nc.clearance_mm:g} mm clearance "
                        f"reaches {w.area_mm2:.2f} mm2 from it, with no room for a "
                        f"{nc.via_mm:g} mm via and none of {w.net}'s copper. No router "
                        "can connect it: move or reroute what surrounds it"
                    ),
                )
            )
        return finish(
            self,
            ctx,
            findings,
            f"{checked} SMD pad(s) checked for a way out to a via site or their net"
            + (
                f", {len(rules.rules)} .kicad_dru clearance rule(s) applied"
                if rules
                else ""
            ),
        )
