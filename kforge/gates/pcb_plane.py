"""PCB-PLANE: a declared plane/pour layer must carry nothing but its own
pour - no signal-routed track segments - and every via of a poured net
must land in that net's main fill on the layer.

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

Vias are deliberately not counted as stray copper - a via crossing a plane
is a hole with clearance, not routed signal, matching check_layers.py
exactly. Design has no Track/Via overlap: Via objects never appear in
design.tracks, so this falls out for free rather than needing a filter.

Second check, hung vias. For a plane layer and a net poured on it, the main
fill is that net's largest filled island on the layer. A via of that net
whose span covers the layer must have its centre inside the main island. One
that does not is joined to the plane in the netlist and not on the board: it
sits in a smaller island cut off from the rest, or in no copper at all.
A net with no fill on the layer is left to `no-pour` and PCB-ZONEFILL.

Origin (MRBP v3, 2026-10-15): two hand-drawn tracks on In2.Cu fenced off part
of the plane. The zone filler dropped the island, a via on IOVDD was left
hanging in bare laminate, and KiCad's DRC reported only an unconnected pad
somewhere else.
"""

from __future__ import annotations

from collections import defaultdict

from kforge.gates.base import Context, Finding, finish, na
from kforge.model import Design, FilledZone, Via
from kforge.model.zones import _point_in_ring

# How many hung via positions one finding lists before "and N more".
_MAX_LISTED = 6


def _area(zone: FilledZone) -> float:
    """Shoelace area of the fill ring. KiCad folds holes into the ring with
    slits that run both ways and cancel, so this is the copper area."""
    pts = zone.points
    total = 0.0
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def _covers(via: Via, layer: str, order: tuple[str, ...]) -> bool:
    """Does the via's copper reach `layer`. A through via reaches every
    copper layer; any other kind only the layers from its top to its bottom
    layer in the board's copper order. A span the stackup cannot place does
    not count: there is nothing to compare it against."""
    if via.kind == "through":
        return True
    if not {layer, via.top_layer, via.bottom_layer} <= set(order):
        return False
    a, b = sorted((order.index(via.top_layer), order.index(via.bottom_layer)))
    return a <= order.index(layer) <= b


def _in(zone: FilledZone, via: Via) -> bool:
    return (
        zone.min_x_mm <= via.x_mm <= zone.max_x_mm
        and zone.min_y_mm <= via.y_mm <= zone.max_y_mm
        and _point_in_ring(via.x_mm, via.y_mm, zone.points)
    )


def _pos(via: Via) -> str:
    return f"({via.x_mm:g}, {via.y_mm:g})"


def _hung_vias(design: Design, layer: str) -> list[Finding]:
    order = design.stackup.copper_layers
    islands: dict[str, list[FilledZone]] = defaultdict(list)
    for z in design.zones:
        if z.layer == layer and z.net:
            islands[z.net].append(z)

    findings = []
    for net in sorted(islands):
        main = max(islands[net], key=_area)
        others = [z for z in islands[net] if z is not main]
        in_island: list[Via] = []
        in_nothing: list[Via] = []
        for v in design.vias:
            if v.net != net or not _covers(v, layer, order) or _in(main, v):
                continue
            (in_island if any(_in(z, v) for z in others) else in_nothing).append(v)
        hung = in_island + in_nothing
        if not hung:
            continue
        shown = ", ".join(_pos(v) for v in hung[:_MAX_LISTED])
        if len(hung) > _MAX_LISTED:
            shown += f" and {len(hung) - _MAX_LISTED} more"
        where = []
        if in_island:
            where.append(f"{len(in_island)} in a separate island")
        if in_nothing:
            where.append(f"{len(in_nothing)} in no copper")
        findings.append(
            Finding(
                key=f"{layer}:hung-via:{net}",
                detail=(
                    f"{layer}: {len(hung)} via(s) of {net} miss the main {net} "
                    f"fill, at {shown} (mm): {', '.join(where)}. Each is "
                    "joined to the plane in the netlist and not on the board"
                ),
            )
        )
    return findings


class PcbPlane:
    id = "PCB-PLANE"
    what = (
        "a layer declared a plane carries only its pour, and its net's vias land in it"
    )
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

            stray: dict[str | None, int] = defaultdict(int)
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

            findings.extend(_hung_vias(design, layer))

        return finish(
            self, ctx, findings, f"{len(plane_layers)} plane layer(s) checked"
        )
