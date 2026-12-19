"""PCB-PLACE: what is placed where it has to be for the circuit to work:
a datasheet's capacitors by their pins, a via in each exposed pad, and a
via in each pour island.

Origin: the ICARUS Rev A.2 main board had a correct netlist and a clean
DRC, and its design review (2026-10-06) still found three blockers, all of
them placement. The boost converter's output capacitor sat 16.8 mm and two
vias from the pin it filters; the radio's supply decoupling sat 14 to 20 mm
from its pins; a regulator decoupling capacitor sat 4.66 mm from its pin.
Each capacitor was on the right net, so SCH-DATASHEET passed, and KiCad's
DRC has no rule for "near". A capacitor that far away is not on the pin at
the frequencies it is there for.

A part fact (kforge.facts.parts) says which pins need a capacitor and how
large. SCH-DATASHEET checks one exists on the net. This checks one stands
within reach of each such pin: the gap between the pin's pad and the
capacitor's pad on the pin's net, copper edge to copper edge, which is the
least track that can join them. Every request needs a capacitor of its own
in reach, as SCH-DATASHEET counts them, so one capacitor cannot stand in
for four pins by being near one of them.

The reach is 3 mm unless kforge.toml says otherwise for the board
([board] cap_distance_mm). The review moved its three to within about
1 mm; 3 mm is a floor for "by the pin", not a target.

A capacitor on the other side of the board under its pin counts as near:
the gap is measured in plan. Whether a via sits between them is not
looked at.

The same review found two more things no rule of KiCad's sees, and both
are checked here from the board alone:

  - An exposed pad with no via in it. The radio's ground pad reached its
    plane only through 0.10 mm tracks to two pins, about 2 nH and 30 ohm
    at 2.4 GHz on the return of a power amplifier and a converter; the
    charger's thermal pad had nowhere to put 0.4 W. A pad the footprint
    marks as its heatsink pad, on a net that is poured, needs at least
    one via in it. How many is the part's business; none is the defect.
  - A pour island with no via. Fifteen islands of ground on the front
    were joined by ten vias, and the cell's negative terminal sat on a
    9 mm2 island with none. An island of a poured net on an outer layer
    needs at least one via or plated hole of its net, or it is tied to
    the rest by a track, or by nothing. `kforge board stitch` adds them.
"""

from __future__ import annotations

import math

from kforge import ForgeError
from kforge.gates.base import Context, Finding, finish, na, unchecked
from kforge.gates.sch_datasheet import _SLACK, capacitor_requests
from kforge.model.vias import absolute_pad_center, in_pad_frame, pad_gap_mm
from kforge.model.zones import _point_in_ring

DEFAULT_REACH_MM = 3.0
# An island smaller than this is the scrap of fill between two pads, not a
# piece of plane anyone meant: 1 mm2 holds no via with its ring.
MIN_ISLAND_MM2 = 1.0
# An unmarked pad this many times its part's median pad, and central, is
# taken as the exposed pad (see _exposed).
EXPOSED_RATIO = 4.0
# The via a pad must be able to hold, on a board that has none to go by.
SMALLEST_VIA_MM = 0.45
# Two pads drawn 3 mm apart must not measure 3.0000001.
_EPS_MM = 1e-6


class _NoNetlist(Exception):
    """The netlist could not be exported, so no capacitor could be checked."""


def _rounded(point: tuple[float, float]) -> tuple[float, float]:
    return (round(point[0], 3), round(point[1], 3))


def _lands(design, ref: str, pin: str):
    """(part, land) for every pad of `ref` with that number: a pin can have
    several, such as a regulator's tab and its centre lead."""
    part = design.parts.get(ref)
    return [(part, land) for land in (part.lands if part else ()) if land.number == pin]


def _gap(design, a: tuple[str, str], b: tuple[str, str]) -> float | None:
    """The least copper gap between pin `a` and pin `b`, each (ref, pin),
    or None when either is not on the board."""
    gaps = [
        pad_gap_mm(pa, la, pb, lb)
        for pa, la in _lands(design, *a)
        for pb, lb in _lands(design, *b)
    ]
    return min(gaps, default=None)


def _stand_by(circuit, ref: str, pin: str, rule) -> list[str]:
    """The pins a rule's capacitor may stand by: the pin itself, and for a
    supply's capacitor the rest of that supply's pins the rule lists."""
    net = circuit.net_of[(ref, pin)]
    return [pin] + [
        p
        for token in rule.near
        for p in circuit.pins_named(ref, token)
        if circuit.net_of[(ref, p)] == net and p != pin
    ]


def _reach(design, circuit, ref: str, by: list[str], cap: str, net: str):
    """The least copper gap from any of the pins `by` to the capacitor's
    pad on their net, or None when one of the two is not on the board."""
    cap_pin = next(p for p in circuit.pins[cap] if circuit.net_of[(cap, p)] == net)
    found = [_gap(design, (ref, p), (cap, cap_pin)) for p in by]
    return min((g for g in found if g is not None), default=None)


def _pins(pin: str, by: list[str]) -> str:
    if len(by) == 1:
        return f"pin {pin}"
    return f"one of pins {', '.join(by[:-1])} or {by[-1]}"


def _area_mm2(points) -> float:
    """A ring's area by the shoelace sum. A filled polygon's holes are
    folded into its one ring by zero-width slits, so they come off."""
    total = 0.0
    for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]):
        total += x1 * y2 - x2 * y1
    return abs(total) / 2


def _holes(design) -> list[tuple[float, float, str | None]]:
    """Every plated hole on the board, as (x, y, net): vias, and the
    through-hole pads of parts, which tie layers together just the same."""
    out = [(v.x_mm, v.y_mm, v.net) for v in design.vias]
    for part in design.parts.values():
        for land in part.lands:
            if land.pad_type == "thru_hole":
                out.append((*absolute_pad_center(part, land), land.net))
    return out


def _exposed(part) -> list:
    """A part's exposed pads: those its footprint marks as heatsink pads,
    or, where it marks none, the one large pad at the centre of its pads.

    Footprints from KiCad's libraries carry the mark. Imported and
    hand-made ones mostly do not: the radio whose ground pad started this
    check had none. So a pad at least EXPOSED_RATIO times the area of the
    part's median pad, lying at the centre of a part with five pads or
    more, is taken as one. A connector's mounting pad is large and at the
    edge, and is not."""
    smd = [l for l in part.lands if l.pad_type == "smd"]
    marked = [l for l in smd if l.heatsink]
    if marked or len(smd) < 5:
        return marked
    areas = sorted(l.size_x_mm * l.size_y_mm for l in smd)
    median = areas[len(areas) // 2]
    big = max(smd, key=lambda l: l.size_x_mm * l.size_y_mm)
    if big.size_x_mm * big.size_y_mm < EXPOSED_RATIO * median:
        return []
    xs, ys = [l.x_mm for l in smd], [l.y_mm for l in smd]
    span = max(max(xs) - min(xs), max(ys) - min(ys))
    off = max(
        abs(big.x_mm - (min(xs) + max(xs)) / 2), abs(big.y_mm - (min(ys) + max(ys)) / 2)
    )
    return [big] if off <= 0.15 * span else []


def exposed_pads_without_a_via(design) -> tuple[int, list[tuple]]:
    """How many exposed pads sit on a net that is poured somewhere, and
    (part, land) for each of them with no plated hole of its net inside."""
    poured = {z.net for z in design.zones if z.net} | {
        z.net for z in design.zone_outlines if z.net
    }
    holes = _holes(design)
    # A pad narrower than the board's smallest via cannot hold one.
    fits = min((v.size_mm for v in design.vias if v.size_mm), default=SMALLEST_VIA_MM)
    bare = []
    looked = 0
    for part in sorted(design.parts.values(), key=lambda p: p.ref):
        for land in _exposed(part):
            if land.net not in poured or min(land.size_x_mm, land.size_y_mm) < fits:
                continue
            looked += 1
            cx, cy = absolute_pad_center(part, land)
            hw, hh = land.size_x_mm / 2, land.size_y_mm / 2
            inside = False
            for x, y, net in holes:
                dx, dy = in_pad_frame(land, x - cx, y - cy)
                if net == land.net and abs(dx) <= hw and abs(dy) <= hh:
                    inside = True
                    break
            if not inside:
                bare.append((part, land))
    return looked, bare


def islands_without_a_via(design) -> tuple[int, list]:
    """How many fill islands of at least MIN_ISLAND_MM2 the outer layers
    hold, and each of them with no plated hole of its net in it. A board
    with one copper layer has nothing a via could tie an island to."""
    if len(design.stackup.copper_layers) < 2:
        return 0, []
    holes = _holes(design)
    bare = []
    looked = 0
    for zone in design.zones:
        if zone.net is None or zone.layer not in ("F.Cu", "B.Cu"):
            continue
        if _area_mm2(zone.points) < MIN_ISLAND_MM2:
            continue
        looked += 1
        tied = any(
            net == zone.net
            and zone.min_x_mm <= x <= zone.max_x_mm
            and zone.min_y_mm <= y <= zone.max_y_mm
            and _point_in_ring(x, y, zone.points)
            for x, y, net in holes
        )
        if not tied:
            bare.append(zone)
    return looked, bare


def _share_out(reach: list[list[int]], caps: int) -> list[int | None]:
    """Give each request a capacitor of its own from those in its reach,
    serving as many requests as can be served: the capacitor's index for
    each request, or None. `reach[i]` lists request i's capacitors, nearest
    first.

    Nearest-first alone gets this wrong: two pins that both reach one
    capacitor, one of which also reaches a second, are both served only if
    the first gives way. So a request may take a capacitor another holds
    when that other can move to one of its own (augmenting paths).
    """
    holder: list[int | None] = [None] * caps

    def place(i: int, seen: set[int]) -> bool:
        for j in reach[i]:
            if j in seen:
                continue
            seen.add(j)
            current = holder[j]
            if current is None or place(current, seen):
                holder[j] = i
                return True
        return False

    for i in range(len(reach)):
        place(i, set())
    served: list[int | None] = [None] * len(reach)
    for j, i in enumerate(holder):
        if i is not None:
            served[i] = j
    return served


class PcbPlace:
    id = "PCB-PLACE"
    what = (
        "each datasheet capacitor is within reach of the pin it serves, and "
        "each exposed pad and pour island has a via"
    )
    stages = frozenset({"layout", "fab"})
    origin = (
        "ICARUS Rev A.2: netlist correct and DRC clean, with an output "
        "capacitor 16.8 mm and two vias from its pin"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        design = ctx.load_pcb()
        findings: list[Finding] = []
        said: list[str] = []

        if ctx.sch is None:
            said.append("no schematic, so no capacitor was checked")
        else:
            try:
                found, evidence = self._capacitors(ctx, design)
            except _NoNetlist as e:
                return unchecked(self, f"netlist export unavailable: {e}")
            findings += found
            if evidence:
                said.append(evidence)

        pads, bare = exposed_pads_without_a_via(design)
        if pads:
            said.append(f"{pads} exposed pad(s), each to have a via in it")
        for part, land in bare:
            findings.append(
                Finding(
                    key=f"{part.ref}:{land.number}:no-via",
                    detail=(
                        f"{part.ref} pad {land.number} ({land.net}), its exposed "
                        f"pad, {land.size_x_mm:g} x {land.size_y_mm:g} mm, has no "
                        "via in it, so it reaches its net's pour or plane only "
                        "through whatever track leaves it. Put vias in the pad "
                        "(PCB-VIAPAD then asks that they are declared plugged "
                        "or capped)"
                    ),
                    at=(_rounded(absolute_pad_center(part, land)),),
                )
            )

        islands, bare = islands_without_a_via(design)
        if islands:
            said.append(
                f"{islands} pour island(s) on the outer layers, each to have a via"
            )
        for zone in bare:
            cx = (zone.min_x_mm + zone.max_x_mm) / 2
            cy = (zone.min_y_mm + zone.max_y_mm) / 2
            findings.append(
                Finding(
                    # An island has no name: its net, its layer and roughly
                    # where it is have to stand for one.
                    key=f"island:{zone.net}:{zone.layer}@{round(cx)},{round(cy)}",
                    detail=(
                        f"an island of {zone.net} on {zone.layer}, "
                        f"{_area_mm2(zone.points):.1f} mm2, has no via or plated "
                        "hole of its net: it is tied to the rest by a track, or "
                        "by nothing. kforge board stitch --net "
                        f"{zone.net} gives it one"
                    ),
                    at=((round(cx, 3), round(cy, 3)),),
                )
            )

        if not findings and all(s.startswith("no ") for s in said):
            return na(
                self,
                (
                    "no schematic to say which capacitor serves which pin"
                    if ctx.sch is None
                    else "no part fact on this board asks for a capacitor"
                )
                + ", and the board has no exposed pad on a poured net and no "
                "pour on an outer layer",
            )
        return finish(self, ctx, findings, "; ".join(said))

    def _capacitors(self, ctx: Context, design) -> tuple[list[Finding], str]:
        """The findings for capacitors out of reach of their pins, and what
        was checked, or "" when no part fact asks for one."""
        reach_mm = ctx.board_config().get("cap_distance_mm", DEFAULT_REACH_MM)
        if (
            isinstance(reach_mm, bool)
            or not isinstance(reach_mm, (int, float))
            or reach_mm <= 0
        ):
            raise ForgeError(
                f"kforge.toml's cap_distance_mm is {reach_mm!r}; it is a distance "
                "in mm, above zero"
            )
        try:
            circuit, wanted = capacitor_requests(ctx)
        except ForgeError as e:
            raise _NoNetlist(str(e)) from e
        if not wanted:
            return [], ""

        findings: list[Finding] = []
        asked = absent = 0
        for pair, requests in sorted(wanted.items(), key=lambda kv: sorted(kv[0])):
            # Stable order: the same pin is the one left over on every run.
            requests = sorted(requests, key=lambda w: (w[1], w[2]))
            caps = [(c, uf) for c, uf in circuit.caps.get(pair, []) if uf is not None]
            # A minimum met by the capacitors together is settled by itself:
            # it takes no capacitor from the pins that each need their own.
            for min_uf, ref, pin, rule, fact in requests:
                if not rule.together:
                    continue
                asked += 1
                if not _lands(design, ref, pin):
                    absent += 1
                    continue
                finding = self._together(
                    design, circuit, ref, pin, rule, min_uf, reach_mm, caps,
                    f"{rule.why} ({fact.source})",
                )  # fmt: skip
                if finding is not None:
                    findings.append(finding)
            requests = [r for r in requests if not r[3].together]
            gaps: list[list[float | None]] = []
            placed = []
            for min_uf, ref, pin, rule, fact in requests:
                asked += 1
                if not _lands(design, ref, pin):
                    absent += 1  # PCB-PARITY reports a part the board lacks
                    continue
                net = circuit.net_of[(ref, pin)]
                by = _stand_by(circuit, ref, pin, rule)
                row: list[float | None] = [
                    None
                    if uf < min_uf * _SLACK
                    else _reach(design, circuit, ref, by, cap, net)
                    for cap, uf in caps
                ]
                gaps.append(row)
                placed.append((min_uf, ref, pin, rule, fact, net, by))

            reach = [
                sorted(
                    (
                        j
                        for j, g in enumerate(row)
                        if g is not None and g <= reach_mm + _EPS_MM
                    ),
                    key=lambda j, row=row: (row[j], caps[j][0]),
                )
                for row in gaps
            ]
            served = _share_out(reach, len(caps))
            taken = {j for j in served if j is not None}
            for i, (min_uf, ref, pin, rule, fact, net, by) in enumerate(placed):
                if served[i] is not None:
                    continue
                finding = self._unserved(
                    design, ref, pin, by, net, min_uf, reach_mm, gaps[i], reach[i],
                    caps, taken, f"{rule.why} ({fact.source})",
                )  # fmt: skip
                if finding is not None:
                    findings.append(finding)

        return findings, (
            f"{asked} capacitor request(s) from part facts, each to stand within "
            f"{reach_mm:g} mm of its pin, pad edge to pad edge"
            + (
                f"; {absent} on a part the board does not have (PCB-PARITY)"
                if absent
                else ""
            )
        )

    def _together(
        self, design, circuit, ref, pin, rule, min_uf, reach_mm, caps, cite
    ) -> Finding | None:
        """The finding for a minimum the capacitors in reach do not add up
        to, or None when they do, or when all of them on the board would
        not: that is SCH-DATASHEET's finding."""
        net = circuit.net_of[(ref, pin)]
        by = _stand_by(circuit, ref, pin, rule)
        placed = sorted(
            (gap, cap, uf)
            for cap, uf in caps
            if (gap := _reach(design, circuit, ref, by, cap, net)) is not None
        )
        near = [(g, c, uf) for g, c, uf in placed if g <= reach_mm + _EPS_MM]
        have = sum(uf for _, _, uf in near)
        if have >= min_uf * _SLACK or sum(uf for _, _, uf in placed) < min_uf * _SLACK:
            return None
        far = [(g, c, uf) for g, c, uf in placed if g > reach_mm + _EPS_MM]
        inside = ", ".join(f"{c} {uf:g} uF" for _, c, uf in near) or "none"
        gap, cap, uf = far[0]
        (part, land), *_ = _lands(design, ref, pin)
        return Finding(
            key=f"{ref}:{pin}:cap-together",
            detail=(
                f"{ref} pin {pin} ({net}) needs at least {min_uf:g} uF within "
                f"{reach_mm:g} mm of {_pins(pin, by)}, from its capacitors "
                f"together; those in reach add up to {have:g} uF ({inside}), and "
                f"the nearest beyond it, {cap} ({uf:g} uF), is {gap:.2f} mm away, "
                f"pad edge to pad edge: {cite}"
            ),
            at=(_rounded(absolute_pad_center(part, land)),),
        )

    def _unserved(
        self,
        design,
        ref,
        pin,
        by,
        net,
        min_uf,
        reach_mm,
        row,
        in_reach,
        caps,
        taken,
        cite,
    ) -> Finding | None:
        """The finding for one request no capacitor in reach is left for, or
        None when no capacitor large enough is on the board at all: that is
        SCH-DATASHEET's finding, and has nothing to do with where."""
        fitting = sorted((g, caps[j][0]) for j, g in enumerate(row) if g is not None)
        if not fitting:
            return None
        free = sorted(
            (g, caps[j][0])
            for j, g in enumerate(row)
            if g is not None and j not in taken
        )
        want = (
            f"{ref} pin {pin} ({net}) needs a capacitor of its own, at least "
            f"{min_uf:g} uF, within {reach_mm:g} mm of {_pins(pin, by)}"
        )
        if in_reach:
            near = [caps[j][0] for j in in_reach]
            there = (
                f"{near[0]} is in reach but serves another pin"
                if len(near) == 1
                else f"{', '.join(near)} are in reach but each serves another pin"
            )
            there += (
                f", and the nearest one left, {free[0][1]}, is {free[0][0]:.2f} mm "
                "away, pad edge to pad edge"
                if free
                else ", and no other is large enough"
            )
        else:
            gap, cap = fitting[0]
            there = f"the nearest, {cap}, is {gap:.2f} mm away, pad edge to pad edge"
        # The distance the detail quotes: with something in reach, the
        # nearest capacitor left over; with nothing in reach, the nearest.
        worst = free[0][0] if in_reach and free else fitting[0][0]
        (part, land), *_ = _lands(design, ref, pin)
        return Finding(
            # An accept is for a capacitor this far off, in whole mm rounded
            # up: accepting 4 mm does not cover the same pin at 15.
            key=f"{ref}:{pin}:cap@{math.ceil(worst - _EPS_MM)}mm",
            detail=f"{want}; {there}: {cite}",
            at=(_rounded(absolute_pad_center(part, land)),),
        )
