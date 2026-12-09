import math
from itertools import pairwise

import pytest

from kforge.gates.base import Context
from kforge.gates.fab_panel import FabPanel
from kforge.model import BoardOutline, Design, EdgeArc, EdgeSegment, Land, Part

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'
BOARD = BoardOutline(min_x_mm=0.0, min_y_mm=0.0, max_x_mm=100.0, max_y_mm=80.0)
# The same rectangle as real Edge.Cuts lines, since clearances are measured
# against the drawn geometry rather than the bounding box.
RECT_EDGES = (
    EdgeSegment(0.0, 0.0, 100.0, 0.0),
    EdgeSegment(100.0, 0.0, 100.0, 80.0),
    EdgeSegment(100.0, 80.0, 0.0, 80.0),
    EdgeSegment(0.0, 80.0, 0.0, 0.0),
)


def _part(ref, x, y, *, rotation=0.0, pad=(0.0, 0.0, 1.0, 1.0), pad_type="smd"):
    px, py, sx, sy = pad
    return Part(
        ref=ref,
        x_mm=x,
        y_mm=y,
        rotation_deg=rotation,
        lands=(
            Land(
                number="1",
                x_mm=px,
                y_mm=py,
                size_x_mm=sx,
                size_y_mm=sy,
                shape="rect",
                pad_type=pad_type,
                # As a board file stores it: the part's angle included.
                rotation_deg=rotation,
            ),
        ),
    )


def _ctx(tmp_path, parts=(), *, keepout=3.0, outline=BOARD, edges=RECT_EDGES, arcs=()):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    if keepout is not None:
        (tmp_path / "kforge.toml").write_text(
            f"[board.panel]\nedge_keepout_mm = {keepout}\n"
        )
    design = Design(
        source=tmp_path / "b.kicad_pcb",
        kind="pcb",
        parts={p.ref: p for p in parts},
        outline=outline,
        edge_segments=tuple(edges),
        edge_arcs=tuple(arcs),
    )
    ctx = Context(repo=tmp_path, pcb=design.source)
    ctx._pcb_design = design
    return ctx


def test_na_without_pcb(tmp_path):
    assert FabPanel().run(Context(repo=tmp_path)).status == "na"


def test_no_keepout_declared_still_applies_the_courtyard_check(tmp_path):
    """The right margin depends on the depaneling process - V-score, mousebite
    or routed - so kforge will not pick one for a repo that hasn't said. That
    only stops the keepout finding: a body over the edge needs no number."""
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 50, 40)], keepout=None))
    assert r.status == "pass"
    assert "no edge keepout is declared" in r.evidence
    assert "kforge.toml" in r.evidence


def test_pad_near_the_edge_is_not_a_finding_without_a_keepout(tmp_path):
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 1.5, 40)], keepout=None))
    assert r.status == "pass"


def test_na_without_an_outline(tmp_path):
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 50, 40)], outline=None, edges=()))
    assert r.status == "na"


def test_na_when_the_outline_is_only_a_bounding_box(tmp_path):
    """A board whose Edge.Cuts forms exist but parse to nothing measurable
    cannot be answered, and answering it from the bounding box is how the
    coupon got a 32mm over-report."""
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 50, 40)], edges=()))
    assert r.status == "na"


def test_part_well_inside_the_keepout_band_passes(tmp_path):
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 50, 40)]))
    assert r.status == "pass"


def test_part_inside_the_band_is_a_finding(tmp_path):
    """1mm from the edge is on the board, so PCB-OUTLINE is happy, and still
    under a V-scoring cutter."""
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 1.5, 40)]))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["R1"]
    assert "1" in r.findings[0].detail


def test_pad_overhanging_the_edge_is_caught_though_the_part_origin_is_on_board(
    tmp_path,
):
    """PCB-OUTLINE checks the footprint's origin only. A part sitting at the
    boundary with its pad hanging over the edge passes that check and still
    can't be built."""
    part = _part("J1", 0.2, 40, pad=(0.0, 0.0, 2.0, 1.0))
    r = FabPanel().run(_ctx(tmp_path, [part]))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["J1"]
    assert "straddles" in r.findings[0].detail


def test_rotation_is_accounted_for(tmp_path):
    """A 1x8mm pad rotated 90 degrees reaches along a different axis; using
    the unrotated box would measure the wrong clearance."""
    upright = _part("U1", 50, 5.0, pad=(0.0, 0.0, 1.0, 8.0))
    assert FabPanel().run(_ctx(tmp_path, [upright])).status == "fail"

    turned = _part("U1", 50, 5.0, rotation=90.0, pad=(0.0, 0.0, 1.0, 8.0))
    assert FabPanel().run(_ctx(tmp_path, [turned])).status == "pass"


def test_one_finding_per_part_not_per_pad(tmp_path):
    many = Part(
        ref="J9",
        x_mm=1.0,
        y_mm=40.0,
        rotation_deg=0.0,
        lands=tuple(
            Land(
                number=str(i),
                x_mm=0.0,
                y_mm=i,
                size_x_mm=1.0,
                size_y_mm=1.0,
                shape="rect",
            )
            for i in range(8)
        ),
    )
    r = FabPanel().run(_ctx(tmp_path, [many]))
    assert [f.key for f in r.findings] == ["J9"]


def test_deliberate_edge_connector_can_be_accepted(tmp_path):
    """Real boards put connectors and mounting holes at the edge on purpose -
    T45's USB shield sits 0.5mm off it. That is a decision to record, not a
    rule to loosen."""
    from kforge.gates.overrides import Override

    ctx = _ctx(tmp_path, [_part("J8", 1.0, 40)])
    ctx.overrides = [
        Override(
            gate="FAB-PANEL",
            key="J8",
            because="edge USB connector, by design",
            date="2026-08-19",
        )
    ]
    r = FabPanel().run(ctx)
    assert r.status == "pass"
    assert [f.key for f in r.accepted] == ["J8"]


def test_a_passing_board_still_reports_how_close_it_got(tmp_path):
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 50, 40), _part("R2", 10, 40)]))
    assert r.status == "pass"
    assert "9.5000" in r.evidence  # R2's pad edge, 10 - 0.5
    assert "+6.5000" in r.evidence  # and how much margin that leaves


def test_part_inside_a_circular_board_measures_to_its_own_rim(tmp_path):
    """The ICARUS coupon's shape: parts sit inside a circular board, so the
    nearest rim point is opposite the pad corner FARTHEST from the centre.
    Getting that backwards reads a part 1.5mm from its rim as comfortably
    clear, which is exactly what the bounding-box version did."""
    rim = EdgeArc(
        cx_mm=50.0,
        cy_mm=40.0,
        r_mm=17.0,
        start_rad=0.0,
        end_rad=0.0,
        counter_clockwise=True,
        full=True,
    )
    # Pad centre 14mm from the rim centre, 1x1 pad: its farthest corner is at
    # hypot(14.5, 0.5) = 14.5086, so the gap to a 17mm rim is 2.4914mm - the
    # corner, not the centre-line, which is the whole point.
    part = _part("R1", 64.0, 40.0)
    r = FabPanel().run(_ctx(tmp_path, [part], keepout=2.0, edges=(), arcs=(rim,)))
    assert r.status == "pass"
    assert "2.4914" in r.evidence

    r = FabPanel().run(_ctx(tmp_path, [part], keepout=3.0, edges=(), arcs=(rim,)))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["R1"]


def test_mechanical_npth_holes_are_not_parts_to_keep_clear(tmp_path):
    """Mouse-bite tab holes sit on the board edge because they ARE the
    depaneling mechanism. The coupon has 64 of them; flagging them would bury
    every real finding."""
    tab = _part("H1", 0.1, 40.0, pad=(0.0, 0.0, 0.5, 0.5), pad_type="np_thru_hole")
    r = FabPanel().run(_ctx(tmp_path, [tab, _part("R1", 50, 40)]))
    assert r.status == "pass", r.findings
    assert "1 of 2 parts measured" in r.evidence


def test_degenerate_outline_is_reported(tmp_path):
    """Zero-area Edge.Cuts means the outline is broken, and every clearance
    measured against it is meaningless."""
    flat = BoardOutline(min_x_mm=10.0, min_y_mm=10.0, max_x_mm=10.0, max_y_mm=90.0)
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 10, 40)], outline=flat))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["outline"]


@pytest.mark.icarus_corpus
def test_corpus_coupon_panel_of_circular_boards(icarus, tmp_path):
    """The 2026-08-20 ICARUS regression, on the board that exposed it.

    Their coupon is an 81x81 panel holding four 17mm circular boards. Against
    the outline's bounding box this gate PASSED a 2mm keepout with "closest is
    2mm", while four connectors sat 1.5705mm from their own rim - it was
    measuring the panel rectangle, an edge belonging to none of the 1372 parts
    on the circles. The numbers below are theirs, computed independently on
    the pcbnew side."""
    pcb = icarus / "coupon-mono/coupon.kicad_pcb"
    if not pcb.exists():
        pytest.skip(f"coupon not present at {pcb}")
    (tmp_path / "kforge.toml").write_text("[board.panel]\nedge_keepout_mm = 2.0\n")

    r = FabPanel().run(Context(repo=tmp_path, pcb=pcb))
    assert r.status == "fail"
    by_ref = {f.key: f.detail for f in r.findings}
    # The four connectors' pads are 1.5705mm from their rim, as measured on
    # the pcbnew side. Their courtyards, which the gate measures too since
    # dyad.ink's switch knobs, come nearer: 0.6696mm. Three fiducials whose
    # pads clear the keepout have courtyards that do not.
    assert sorted(by_ref) == ["FID1", "FID2", "FID3", "J1", "J2", "J3", "J4"]
    assert "0.6696" in by_ref["J1"] and "courtyard edge" in by_ref["J1"]
    assert "1.2500" in by_ref["FID1"]
    # 64 mouse-bite NPTH holes skipped: they are the depaneling mechanism, and
    # flagging them would bury these findings.
    assert "1311 of 1375 parts measured" in r.evidence


def test_pad_near_a_corner_arc_measures_the_arc_not_its_whole_circle(tmp_path):
    """A rounded corner is a quarter of a circle. A pad overlapping the other
    three quarters is not on the edge: a slide switch's mounting pad 1.95 mm
    from a 2 mm corner arc was reported as straddling the outline."""
    corner = EdgeArc(
        cx_mm=2.0,
        cy_mm=78.0,
        r_mm=2.0,
        start_rad=math.pi / 2,
        end_rad=math.pi,
        counter_clockwise=True,
    )
    # Overlaps the circle's far side at (2, 76); the arc ends at (0, 78).
    part = _part("SW1", 3.1, 75.5, pad=(0.0, 0.0, 2.2, 3.5))
    r = FabPanel().run(_ctx(tmp_path, [part], keepout=0.5, arcs=(corner,)))
    assert r.status == "pass", r.findings


def test_a_slanted_pad_that_crosses_the_edge_is_not_reported_clear(tmp_path):
    """A 3 x 0.5 mm pad at 45 degrees, its centre 1.2 mm
    from a straight edge, reaches 1.24 mm and crosses the edge. Boxed
    unrotated it measured 0.95 mm clear. Parts turned around the rim of a
    round board are placed exactly like this."""
    land = Land(
        number="1",
        x_mm=0,
        y_mm=0,
        size_x_mm=3.0,
        size_y_mm=0.5,
        shape="rect",
        pad_type="smd",
        rotation_deg=45.0,
    )
    part = Part(ref="R1", x_mm=1.2, y_mm=40.0, lands=(land,))
    r = FabPanel().run(_ctx(tmp_path, [part], keepout=0.5))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["R1"]


# --- courtyard -------------------------------------------------------------

EDGE_LINES = "".join(
    f'(gr_line (start {a}) (end {b}) (layer "Edge.Cuts") (width 0.1))\n'
    for a, b in (
        ("0 0", "100 0"),
        ("100 0", "100 80"),
        ("100 80", "0 80"),
        ("0 80", "0 0"),
    )
)


def _rect(x0, y0, x1, y1, layer="F.CrtYd"):
    return (
        f'(fp_rect (start {x0} {y0}) (end {x1} {y1}) (layer "{layer}") '
        "(stroke (width 0.05) (type solid)) (fill no))"
    )


def _lines(x0, y0, x1, y1, layer="F.CrtYd"):
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    return "".join(
        f'(fp_line (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (layer "{layer}") '
        "(stroke (width 0.05) (type solid)))"
        for a, b in pairwise(corners)
    )


def _poly(x0, y0, x1, y1, layer="F.CrtYd"):
    return (
        f"(fp_poly (pts (xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) "
        f'(xy {x0} {y1})) (layer "{layer}") (stroke (width 0.05) (type solid)) '
        "(fill no))"
    )


def _fp(ref, x, y, graphics="", *, rot=0, side="F"):
    return (
        f'(footprint "Lib:X" (layer "{side}.Cu") (at {x} {y} {rot})\n'
        f'  (property "Reference" "{ref}" (at 0 0))\n'
        f"  {graphics}\n"
        f'  (pad "1" smd rect (at 0 0) (size 1 1) (layers "{side}.Cu")))\n'
    )


def _board_ctx(tmp_path, *footprints, keepout=None):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        + EDGE_LINES
        + "".join(footprints)
        + ")"
    )
    if keepout is not None:
        (tmp_path / "kforge.toml").write_text(
            f"[board.panel]\nedge_keepout_mm = {keepout}\n"
        )
    return Context(repo=tmp_path, pcb=pcb)


def test_courtyard_inside_the_edge_passes_and_is_not_na(tmp_path):
    ctx = _board_ctx(tmp_path, _fp("J1", 90, 40, _rect(-2, -2, 2, 2)))
    r = FabPanel().run(ctx)
    assert r.status == "pass", r.findings
    assert "1 courtyard(s) checked" in r.evidence
    assert "no edge keepout is declared" in r.evidence


@pytest.mark.parametrize("draw", [_rect, _lines, _poly])
def test_courtyard_past_the_edge_is_a_finding_whatever_shape_draws_it(tmp_path, draw):
    """dyad.ink: a switch knob 0.10mm past the edge, its pad 0.75mm inside."""
    ctx = _board_ctx(tmp_path, _fp("SW1", 98, 40, draw(-2, -2, 2.1, 2)))
    r = FabPanel().run(ctx)
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["overhang:SW1"]
    assert "0.10mm" in r.findings[0].detail
    assert "--accept" in r.findings[0].detail


def test_overhang_on_a_footprint_rotated_90_degrees(tmp_path):
    """KiCad's Y-down frame: at 90 degrees a local +y offset points to board
    +x. Rotated the wrong way the courtyard would end 3.1mm to the left."""
    ctx = _board_ctx(tmp_path, _fp("J1", 97, 40, _rect(-2, -2, 2, 3.1), rot=90))
    r = FabPanel().run(ctx)
    assert [f.key for f in r.findings] == ["overhang:J1"]
    assert "0.10mm" in r.findings[0].detail

    # The same body turned the other way round stays on the board.
    ctx = _board_ctx(tmp_path, _fp("J1", 97, 40, _rect(-2, -3.1, 2, 2), rot=90))
    assert FabPanel().run(ctx).status == "pass"


@pytest.mark.parametrize("rot", [0, 90])
def test_overhang_on_a_back_side_footprint(tmp_path, rot):
    """A board file keeps a back-side footprint's graphics already flipped,
    on B.CrtYd, in the frame its pads are in: the same placement applies."""
    if rot == 0:
        graphics, at = _rect(-2, -2, 2.1, 2, "B.CrtYd"), 98
    else:
        graphics, at = _rect(-2, -2, 2, 3.1, "B.CrtYd"), 97
    ctx = _board_ctx(tmp_path, _fp("J1", at, 40, graphics, rot=rot, side="B"))
    r = FabPanel().run(ctx)
    assert [f.key for f in r.findings] == ["overhang:J1"]
    assert "0.10mm" in r.findings[0].detail


def test_part_with_no_courtyard_is_skipped(tmp_path):
    """Its pads are 0.2mm from the edge, but with no keepout declared and no
    courtyard there is nothing to measure."""
    r = FabPanel().run(_board_ctx(tmp_path, _fp("TP1", 99.8, 40)))
    assert r.status == "pass"
    assert "0 courtyard(s) checked" in r.evidence


def test_courtyard_nearer_than_the_keepout_fails_under_the_part_key(tmp_path):
    """Pads 3.5mm in clear a 3mm keepout; the courtyard, 2mm from the edge, does
    not, and the finding says so."""
    # Pad at x = 96.5 (3.5 from the edge, 3.0 to its edge); courtyard to x = 98.
    ctx = _board_ctx(tmp_path, _fp("J1", 96.5, 40, _rect(-2, -2, 1.5, 2)), keepout=3.0)
    r = FabPanel().run(ctx)
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["J1"]
    assert "courtyard" in r.findings[0].detail
    assert "2.0000mm" in r.findings[0].detail


def test_pad_nearer_than_the_courtyard_is_named_as_the_pad(tmp_path):
    ctx = _board_ctx(tmp_path, _fp("J1", 98, 40, _rect(-1, -1, 1, 1)), keepout=3.0)
    # pad edge 1.5mm out; courtyard (to x = 99) is 1.0 from the edge, nearer.
    r = FabPanel().run(ctx)
    assert "courtyard" in r.findings[0].detail
    ctx = _board_ctx(tmp_path, _fp("J2", 98, 40), keepout=3.0)
    r = FabPanel().run(ctx)
    assert [f.key for f in r.findings] == ["J2"]
    assert "pad edge" in r.findings[0].detail


def test_courtyard_clear_of_the_keepout_passes(tmp_path):
    ctx = _board_ctx(tmp_path, _fp("J1", 90, 40, _rect(-2, -2, 2, 2)), keepout=3.0)
    assert FabPanel().run(ctx).status == "pass"


def test_an_overhanging_part_is_reported_once_with_a_keepout_declared(tmp_path):
    ctx = _board_ctx(tmp_path, _fp("SW1", 98, 40, _rect(-2, -2, 2.1, 2)), keepout=3.0)
    r = FabPanel().run(ctx)
    assert [f.key for f in r.findings] == ["overhang:SW1"]


def test_an_intended_overhang_can_be_accepted(tmp_path):
    from kforge.gates.overrides import Override

    ctx = _board_ctx(tmp_path, _fp("J1", 98, 40, _rect(-2, -2, 2.1, 2)))
    ctx.overrides = [
        Override(
            gate="FAB-PANEL",
            key="overhang:J1",
            because="connector mouth over the edge, by design",
            date="2026-10-17",
        )
    ]
    r = FabPanel().run(ctx)
    assert r.status == "pass"
    assert [f.key for f in r.accepted] == ["overhang:J1"]


def test_courtyard_only_check_is_still_na_without_a_pcb_or_an_outline(tmp_path):
    assert FabPanel().run(Context(repo=tmp_path)).status == "na"
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 50, 40)], keepout=None, edges=()))
    assert r.status == "na"


def test_courtyard_past_a_round_board_rim_and_drawn_as_a_circle(tmp_path):
    """A 17mm rim centred at (50, 40); a round courtyard of radius 2 centred
    15.6mm out reaches 17.6mm, 0.60mm past it."""
    (tmp_path / "b.kicad_pcb").write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '(gr_circle (center 50 40) (end 67 40) (layer "Edge.Cuts") '
        "(stroke (width 0.1) (type solid)) (fill no))\n"
        + _fp(
            "J1",
            65.6,
            40,
            '(fp_circle (center 0 0) (end 2 0) (layer "F.CrtYd") '
            "(stroke (width 0.05) (type solid)) (fill no))",
        )
        + ")"
    )
    r = FabPanel().run(Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb"))
    assert [f.key for f in r.findings] == ["overhang:J1"]
    assert "0.60mm" in r.findings[0].detail
