"""PCB-PLANE: a declared plane/pour layer must carry nothing but its own
pour - no signal-routed track segments.

Origin: ICARUS's own coupon-mono/scripts/check_layers.py - a full
Freerouting run reported 14 unrouted of 2648 with zero DRC violations, but
had actually routed 169 nets and 1578 track segments onto an inner ground
plane, because KiCad's own Specctra export declares every copper layer
`(type signal)` and the router believed it. KiCad's own DRC has no
opinion here either: a track on a plane layer with correct clearance is
perfectly legal copper. It's only wrong because of what that layer is
FOR, and nothing in the file format states that intent.

Which layers are planes has to be declared (kforge.toml's [board]
plane_layers) - same shape as the ampacity gate's target net and
FAB-STACKUP's expected layer count: kforge can't infer it from the board
alone, so an undeclared repo gets no finding either way, not a guess.

Vias are deliberately not counted - a via crossing a plane is a hole with
clearance, not routed signal, matching check_layers.py exactly. Design
has no Track/Via overlap: Via objects never appear in design.tracks, so
this falls out for free rather than needing a filter.
"""

from __future__ import annotations

from collections import defaultdict

from kforge.gates.base import Context, Finding, finish, na


class PcbPlane:
    id = "PCB-PLANE"
    stages = frozenset({"layout", "fab"})
    origin = (
        "ICARUS: a full Freerouting run put 169 nets/1578 track segments on "
        "an inner ground plane with zero DRC violations - KiCad's own DRC "
        "has no opinion on what a layer is FOR"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        plane_layers = ctx.board_config().get("plane_layers", [])
        if not plane_layers:
            return na(self, "no plane_layers declared in kforge.toml")

        design = ctx.load_pcb()

        findings = []
        for layer in plane_layers:
            allowed = {z.net for z in design.zones if z.layer == layer and z.net}
            if not allowed:
                findings.append(
                    Finding(
                        key=f"{layer}:no-pour",
                        detail=f"{layer}: no pour - it would fabricate as bare laminate",
                    )
                )
                continue

            stray: dict[str, int] = defaultdict(int)
            for t in design.tracks:
                if t.layer == layer and t.net not in allowed:
                    stray[t.net] += 1

            # One finding for each foreign net. A plane may carry one signal
            # on purpose, and accepting that must not also accept the next
            # net to stray onto it; nor should the key change with how many
            # segments a re-route happens to leave.
            who = ", ".join(sorted(allowed))
            for net in sorted(stray, key=lambda n: (-stray[n], n or "")):
                name = net or "(no net)"
                findings.append(
                    Finding(
                        key=f"{layer}:stray:{name}",
                        detail=(
                            f"{layer}: {stray[net]} track segment(s) of {name} "
                            f"on a plane poured for {who}"
                        ),
                    )
                )

        return finish(
            self, ctx, findings, f"{len(plane_layers)} plane layer(s) checked"
        )
