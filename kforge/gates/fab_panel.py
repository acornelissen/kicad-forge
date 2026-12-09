"""FAB-PANEL: nothing built inside the band the depaneling process needs.

PCB-OUTLINE already asks whether a part is on the board at all - a binary
containment test against the outline's bounding box, born from four mounting
holes that sat 50mm off the profile. Panelization asks a harder version of the
same question: not "is it on the board" but "is it far enough in". A V-scoring
wheel needs room to run, a mousebite tab needs somewhere to break, and a part
sitting 1mm off the edge is fully on the board, passes PCB-OUTLINE, passes
DRC, and still fouls the cutter.

Three things separate this from PCB-OUTLINE and make it worth its own gate:

  * It measures PADS, not footprint origins. A connector placed at the
    boundary has its origin comfortably inside the outline and its pads
    hanging over the edge. Containment testing the origin cannot see that.
  * It measures a distance, not a boolean, so the evidence line says how close
    the closest part got even when the board passes - the number a person
    actually wants before committing to a panel.
  * It measures the COURTYARD too, because pads cannot see a body. dyad.ink
    main, 2026-10-17: two side switches had knobs standing 0.10mm past the
    right board edge (courtyard to x = 93.44mm, Edge.Cuts at 93.30) with
    their pads 0.75mm inside, onto an edge the fab's panel V-cuts against a
    5mm rail. A courtyard that goes past the edge is a finding (key
    "overhang:REF") whether or not a panel keepout is declared, since a body
    over the cutter path is wrong for any depaneling process. An overhang
    that is meant - a connector's mouth over the edge - is recorded with
    --accept. A footprint with no courtyard has nothing to measure here.
    With a keepout declared, a part's gap is the smaller of its pad gap and
    its courtyard gap, and the finding says which. Courtyard shapes are
    taken from F.CrtYd and B.CrtYd (kforge.model.courtyard); arcs and
    circles are flattened to 0.002mm, always inside the true curve.

Copper-to-edge is deliberately NOT checked here: KiCad's own DRC has a
min_copper_edge_clearance rule for exactly that, and PCB-DRC already reports
its violations. Two gates disagreeing about the same rule is worse than one
gate owning it.

The keepout distance is opt-in (kforge.toml's [board.panel]), because the right
number is a property of the depaneling process - V-score, mousebite, routed -
and not of the board. Same stance as FAB-STACKUP and PCB-PLANE: an undeclared
repo gets no keepout finding rather than a guess. The courtyard overhang check
needs no such number, so it runs regardless.

Real boards put things at the edge on purpose. T45's USB shield sits 0.5mm
off it and its mounting holes 0.5-0.95mm; those are decisions, and the
override mechanism is where a decision gets recorded with a reason. This gate
deliberately does not try to infer intent from a reference designator.

Clearances are measured against Edge.Cuts as drawn - every segment and arc,
including internal cutouts and the routed slots between boards on a panel.
The first version of this gate used kforge.model.BoardOutline's bounding box
and the 2026-08-20 ICARUS field report showed what that is worth on the board
this gate was written for: their coupon is an 81x81 panel holding four 17mm
circular boards, and the box over-reported clearance by up to 32.9mm. A
mouse-bite tab hole 0.017mm from its slot read as 32.93mm from the panel
rectangle; four connectors 1.57mm from their own rim passed a 2mm keepout.
Only three of 1375 parts were anywhere near the rectangle being measured -
the box was not approximating the board, it was describing a different one.

Pads whose type is np_thru_hole are skipped. On that same coupon the 64
mouse-bite holes measure ~0mm to the edge because they ARE the depaneling
mechanism, and flagging them would have buried four real findings under 64
false ones.

Origin: the first version was scoped narrow on purpose. KiKit already owns
panelization end to end and kforge should not compete with it; this is the
pre-flight you run before handing a board to KiKit or to a fab's panel
service.
"""

from __future__ import annotations

from kforge.gates.base import Context, Finding, finish, na
from kforge.model import Design, Part
from kforge.model.courtyard import EdgeIndex
from kforge.model.outline import box_gap_to_edge
from kforge.model.vias import absolute_pad_center, box_half_extents

_DEGENERATE_MM = 0.001  # an outline thinner than this has no area worth measuring


def _edge_gap_mm(design: Design, part: Part) -> float | None:
    """Clearance from the part's nearest copper pad to the nearest board edge.
    None for a part with nothing to measure - no pads, or only the mechanical
    NPTH holes that cut the board rather than sit on it."""
    gaps = []
    for land in part.lands:
        if land.pad_type == "np_thru_hole":
            continue
        cx, cy = absolute_pad_center(part, land)
        hw, hh = box_half_extents(land)
        gap = box_gap_to_edge(design, cx, cy, hw, hh)
        if gap is not None:
            gaps.append(gap)
    return min(gaps) if gaps else None


class FabPanel:
    id = "FAB-PANEL"
    what = "nothing sits in the band along the edge that depaneling needs"
    stages = frozenset({"layout", "fab"})
    origin = (
        "A part 1mm off the edge is on the board, passes "
        "PCB-OUTLINE and DRC, and still fouls a V-scoring cutter. dyad.ink "
        "main: two switch knobs stood 0.10mm past an edge that was V-cut, "
        "with their pads 0.75mm inside it"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        keepout = ctx.board_config().get("panel", {}).get("edge_keepout_mm") or 0.0

        design = ctx.load_pcb()
        outline = design.outline
        if outline is None or not (design.edge_segments or design.edge_arcs):
            return na(self, "no Edge.Cuts geometry found; nothing to measure against")

        width = outline.max_x_mm - outline.min_x_mm
        height = outline.max_y_mm - outline.min_y_mm
        if width < _DEGENERATE_MM or height < _DEGENERATE_MM:
            return finish(
                self,
                ctx,
                [
                    Finding(
                        key="outline",
                        detail=(
                            f"Edge.Cuts bounding box is {width:g} x {height:g}mm, "
                            "which has no area - the outline is broken and every "
                            "clearance measured against it would be meaningless"
                        ),
                    )
                ],
                f"degenerate outline: {width:g} x {height:g}mm",
            )

        findings = []
        closest = None
        checked = 0
        courtyards = 0
        index = EdgeIndex(design)
        for ref in sorted(design.parts):
            part = design.parts[ref]
            pad_gap = _edge_gap_mm(design, part)
            if pad_gap is None:
                continue
            checked += 1
            gap, what = pad_gap, "pad edge"

            clearance = index.courtyard_clearance(part, keepout)
            if clearance is not None:
                courtyards += 1
                if clearance.overhang_mm > 0.0:
                    findings.append(
                        Finding(
                            key=f"overhang:{ref}",
                            detail=(
                                f"{ref}'s courtyard stands "
                                f"{clearance.overhang_mm:.2f}mm past the board "
                                "edge. An overhang that is meant (a connector's "
                                "mouth over the edge) is recorded with --accept"
                            ),
                        )
                    )
                    continue
                if clearance.gap_mm is not None and clearance.gap_mm < gap:
                    gap, what = clearance.gap_mm, "courtyard edge"

            if closest is None or gap < closest:
                closest = gap
            if keepout and gap < keepout:
                if gap == 0.0 and what == "pad edge":
                    # Zero means the Edge.Cuts drawing passes through the pad
                    # itself, not merely that it is close: the part overhangs
                    # the board edge or sits on the rout line.
                    detail = (
                        f"{ref} straddles the board edge - an Edge.Cuts drawing "
                        f"passes through the pad, inside the {keepout:g}mm "
                        "depaneling keepout"
                    )
                else:
                    detail = (
                        f"{ref} sits {gap:.4f}mm from the nearest board edge, "
                        f"inside the {keepout:g}mm depaneling keepout "
                        f"({what} to Edge.Cuts)"
                    )
                findings.append(Finding(key=ref, detail=detail))

        edges = len(design.edge_segments) + len(design.edge_arcs)
        if not keepout:
            return finish(
                self,
                ctx,
                findings,
                f"{courtyards} courtyard(s) checked against {edges} Edge.Cuts "
                "primitive(s); no edge keepout is declared in kforge.toml "
                "([board.panel] edge_keepout_mm = ...)",
            )
        if closest is None:
            margin = "nothing measurable"
        else:
            # Four decimals and the margin, both deliberately: "closest is 2mm"
            # against a 2mm keepout hid a 4um pass on the coupon, and a reader
            # cannot see how near a run came to failing from a rounded number.
            margin = (
                f"closest {closest:.4f}mm, {closest - keepout:+.4f}mm against the "
                f"{keepout:g}mm keepout"
            )
        return finish(
            self,
            ctx,
            findings,
            f"{checked} of {len(design.parts)} parts measured against "
            f"{edges} Edge.Cuts primitive(s), {courtyards} courtyard(s) among "
            f"them; {margin}",
        )
