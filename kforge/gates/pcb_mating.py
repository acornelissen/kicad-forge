"""PCB-MATING: every part something mates with keeps parts out of its path.

A card goes into a microSD socket, a cable into an FPC connector, a plug
into a USB receptacle. Nothing on a board said where, so a capacitor sat in
front of dyad.ink main's microSD socket and DRC, courtyards and every gate
passed; review caught it before the order (2026-10-17). The fix was a rule area in the socket's footprint,
named "card path", that keeps footprints out: KiCad's DRC then holds every
part to it.

A part mates when kforge has a mating fact for its LCSC number
(kforge.facts.mating) or it sits on KiCad's own Connector_Card,
Connector_USB or Connector_FFC-FPC footprint. It passes when a rule area
that keeps footprints out, on its side of the board, is drawn in its own
footprint or on the board touching its courtyard, or when its courtyard
crosses the board's outline: its opening then faces off the board, and
the plug goes in from outside (MRBP's USB-C). A part at the edge whose
opening faces inward passes too. The gate does not check
that the area is on the opening's side or deep enough: that is the
drawing's job, and KiCad enforces what is drawn.

When a rule area keeps footprints out and the board is routed with
Freerouting, start it at the front of the part's pads: the router reads it
as a keep-out for tracks too.
"""

from __future__ import annotations

import itertools
import math

from kforge.facts import fact_conflicts
from kforge.facts.mating import kicad_library_mates, load_mating_facts
from kforge.gates.base import UNCHECKED_KEY, Context, Finding, finish, na
from kforge.model.courtyard import EdgeIndex
from kforge.model.vias import absolute_pad_center, absolute_point
from kforge.model.zones import _point_in_ring

# A board rule area this close to a courtyard is that part's.
_TOUCH_MM = 0.5
_SIDE = {"F": "F.Cu", "B": "B.Cu"}


def _on_side(layers: tuple[str, ...], side: str | None) -> bool:
    copper = _SIDE.get(side or "F", "F.Cu")
    return any(x in (copper, "*.Cu", "F&B.Cu") for x in layers)


def _outline(part) -> list[list[tuple[float, float]]]:
    """The part's courtyard as polylines in board coordinates, or its pads'
    rectangles, closed, when it draws none."""
    lines = [[absolute_point(part, x, y) for x, y in line] for line in part.courtyard]
    if any(lines):
        return [line for line in lines if line]
    out = []
    for land in part.lands:
        cx, cy = absolute_pad_center(part, land)
        hx, hy = land.size_x_mm / 2, land.size_y_mm / 2
        corners = [
            (cx - hx, cy - hy),
            (cx + hx, cy - hy),
            (cx + hx, cy + hy),
            (cx - hx, cy + hy),
        ]
        out.append(corners + corners[:1])
    return out


def _segment_distance(p, a, b) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = dx * dx + dy * dy
    t = (
        0.0
        if length == 0
        else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length))
    )
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _touches(outline: list[list[tuple[float, float]]], ring) -> bool:
    """Whether a rule area's outline comes within _TOUCH_MM of a part's
    outline, edge to edge, or holds one of its points. Both ways round: an
    area narrower than the courtyard, flush in front of it, has no courtyard
    corner near it, only an edge (dyad.ink's FH34SRJ cable paths)."""
    points = [p for line in outline for p in line]
    if any(_point_in_ring(x, y, ring) for x, y in points):
        return True
    area_edges = list(zip(ring, ring[1:] + ring[:1]))
    part_edges = [e for line in outline for e in itertools.pairwise(line)]
    return any(
        _segment_distance(p, a, b) <= _TOUCH_MM for p in points for a, b in area_edges
    ) or any(
        _segment_distance(p, a, b) <= _TOUCH_MM for p in ring for a, b in part_edges
    )


class PcbMating:
    id = "PCB-MATING"
    what = (
        "every part a card, cable or plug goes into keeps other parts out of its path"
    )
    stages = frozenset({"layout", "fab"})
    origin = (
        "dyad.ink main had C35 in front of its microSD socket's opening, "
        "with DRC, courtyards and every gate passing; review caught it "
        "before the order (2026-10-17)"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        design = ctx.load_pcb()
        facts = load_mating_facts(ctx.repo)
        findings = [
            Finding(key=f"fact:{c.key}", detail=c.detail)
            for c in fact_conflicts(ctx.repo)
            if c.kind == "mating"
        ]
        mating = []
        for part in sorted(design.parts.values(), key=lambda p: p.ref):
            if part.dnp or not part.lands:
                continue
            found = facts.find(part)
            if found.status == "conflict":
                # Which fact holds, and so what goes in, is not this gate's
                # to guess, nor an override's to settle.
                findings.append(
                    Finding(
                        key=f"{UNCHECKED_KEY}:{part.ref}",
                        detail=(
                            f"{part.ref}: {found.detail}. Whether something "
                            "mates with it was not checked"
                        ),
                    )
                )
                continue
            what = found.fact.what if found.fact is not None else None
            if found.doubt and found.fact is not None:
                findings.append(
                    Finding(
                        key=f"identity:{part.ref}",
                        detail=(
                            f"{part.ref}: {found.doubt}. It was checked against "
                            f"the fact for {found.fact.ident.label}"
                        ),
                    )
                )
            what = what or kicad_library_mates(part.footprint)
            if what is not None:
                mating.append((part, what))
        if not mating and not findings:
            return na(self, "no part a card, cable or plug goes into")

        edges = EdgeIndex(design)
        at_edge = 0
        for part, what in mating:
            # A courtyard that crosses the board's outline faces its opening
            # off the board: the plug goes in from outside (MRBP's USB-C).
            clear = edges.courtyard_clearance(part, 0.0)
            if clear is not None and clear.overhang_mm > 0:
                at_edge += 1
                continue
            outline = _outline(part)
            kept = any(
                _on_side(k.layers, part.side)
                and (k.ref == part.ref or (not k.ref and _touches(outline, k.points)))
                for k in design.rule_areas
                if "footprints" in k.forbids
            )
            if kept:
                continue
            findings.append(
                Finding(
                    key=part.ref,
                    detail=(
                        f"{part.ref} takes {what}, and no rule area keeps other parts "
                        "out of its path. Draw one that does not allow footprints, in "
                        "its footprint or on the board in front of its opening; for "
                        "Freerouting, start it at the front of its pads"
                    ),
                )
            )
        return finish(
            self,
            ctx,
            findings,
            f"{len(mating)} part(s) something mates with checked for a parts "
            f"keep-out, {at_edge} of them across the board edge",
        )
