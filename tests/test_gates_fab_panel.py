import math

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


def test_na_when_no_keepout_is_declared(tmp_path):
    """The right margin depends on the depaneling process - V-score, mousebite
    or routed - so kforge will not pick one for a repo that hasn't said."""
    r = FabPanel().run(_ctx(tmp_path, [_part("R1", 50, 40)], keepout=None))
    assert r.status == "na"
    assert "kforge.toml" in r.evidence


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
    assert [f.key for f in r.findings] == ["J1", "J2", "J3", "J4"]
    assert "1.5705" in r.findings[0].detail
    # 64 mouse-bite NPTH holes skipped: they are the depaneling mechanism, and
    # flagging them would bury these four findings.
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
