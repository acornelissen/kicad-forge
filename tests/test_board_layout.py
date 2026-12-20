"""kforge.board.layout: the geometry board place packs against, read from
the board file the way pcbnew read it, so board place needs no KiCad.

Expected values are what KiCad 10.0.9's pcbnew reported for the same file
through the SWIG layout mode this reader replaced (GetBoardPolygonOutlines,
PAD::GetBoundingBox, FOOTPRINT::GetCourtyard), in the outline drawing's
frame: mm, y up.
"""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board.layout import _arc_polyline, read_layout

FIXTURES = Path(__file__).parent / "fixtures"
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "qwiic-power"


def test_a_kicad_11_board_reads_as_the_kicad_10_board_it_was_saved_from():
    """KiCad 11 places a footprint with (transform (translate) (rotate));
    read as KiCad 10's (at X Y R), it is the same board."""
    old = read_layout(FIXTURES / "kicad11" / "placed-10.kicad_pcb")
    new = read_layout(FIXTURES / "kicad11" / "placed-11.kicad_pcb")
    assert asdict(new) == asdict(old)
    r1, j1 = new.parts["R1"], new.parts["J1"]
    assert (r1["side"], r1["pos"], r1["rot"]) == ("F", [20.0, -10.0], 90.0)
    assert r1["box"] == [19.205, -11.545, 20.795, -8.455]
    assert [p["pos"] for p in r1["pads"]] == [[20.0, -10.8], [20.0, -9.2]]
    assert r1["pads"][0]["box"] == [19.55, -11.2, 20.45, -10.4]
    # J1 is flipped to the back and turned 30 degrees.
    assert (j1["side"], j1["pos"], j1["rot"]) == ("B", [30.5, -12.25], 30.0)
    assert j1["box"] == [28.2248, -14.1592, 32.7752, -10.3408]
    assert j1["pads"][0] == {
        "num": "1", "net": "GND", "pos": [29.4608, -12.85],
        "box": [28.6528, -13.7495, 30.2688, -11.9505], "sides": ["B"],
    }  # fmt: skip
    # Brought to the front and turned square, as sync would place it.
    assert j1["shapes"]["F"]["90"] == {
        "pads": {"1": [0.0, -1.2], "2": [0.0, 1.2]},
        "box": [-1.045, -2.045, 1.045, 2.045],
    }
    assert new.tracks == [[19.2, -10.0, 25.0, -10.0, 0.25, "F", "GND"]]
    # J1's lone Edge.Cuts line closes nothing, so the board has no closed
    # outline at all: pcbnew gave none.
    assert new.outline == [] and new.holes == []
    assert new.clearance == 0.0  # no project file: KiCad's default


def test_an_arc_is_split_where_kicad_splits_it():
    """A board corner of dyad.ink's: a 1 mm arc met by a line 1 nm short of
    its end. KiCad draws the arc from the line's end and snaps the centre to
    a round 0.1 um; without that the corner came out 0.2 um off pcbnew's
    outline. These are pcbnew's points, in KiCad's nanometres."""
    pts = _arc_polyline(
        (22699999, 34770001), (21992893, 35062894), (21700000, 35770001), 5000
    )
    assert pts == [
        (22699999, 34770001), (22601745, 34772409), (22409012, 34810746),
        (22227462, 34885946), (22064072, 34995121), (21925119, 35134073),
        (21815945, 35297464), (21740745, 35479014), (21702408, 35671747),
        (21700000, 35770001),
    ]  # fmt: skip


def test_the_example_reads_as_pcbnew_read_it():
    layout = read_layout(EXAMPLE / "qwiic-power.kicad_pcb")
    assert layout.clearance == 0.1
    assert sorted(map(tuple, layout.outline[0])) == [
        (0.0, 0.0), (0.0, 18.0), (24.0, 0.0), (24.0, 18.0),
    ]  # fmt: skip
    assert layout.holes == []
    assert layout.vias == [
        [19.996, 4.2827, 0.6, ["F", "B"]],
        [20.0668, 11.2211, 0.6, ["F", "B"]],
    ]
    assert len(layout.tracks) == 81
    c1 = layout.parts["C1"]
    # The courtyard as pcbnew measures it: shrunk by its 0.005 mm arc
    # error, then grown by its 0.05 mm line width.
    assert c1["box"] == [10.485, 5.635, 13.535, 7.185]
    assert c1["pads"][0]["box"] == [10.785, 5.935, 11.685, 6.885]
    shape = c1["shapes"]["B"]["90"]
    assert shape["pads"] == {"1": [0.0, pytest.approx(-0.775)],
                             "2": [0.0, pytest.approx(0.775)]}  # fmt: skip
    assert shape["box"] == pytest.approx([-0.775, -1.525, 0.775, 1.525])
    assert layout.parts["U1"]["box"] == [10.405, 7.255, 14.595, 10.745]
    # A round courtyard: Clipper here and Clipper2 in KiCad round the
    # shrunk circle's points a nanometre apart.
    fid = layout.parts["FID1"]
    assert fid["box"] == pytest.approx([8.7025, 2.6038, 11.295, 5.1963], abs=1.5e-4)
    assert fid["shapes"] == {}


def _board(tmp_path: Path, footprints: str) -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
        '  (layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n'
        '  (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1)) (layer "Edge.Cuts"))\n'
        f"{footprints})\n"
    )
    return pcb


def test_a_footprint_s_closed_edge_cut_is_a_hole_in_the_board(tmp_path):
    """A mounting hole drawn on Edge.Cuts inside its footprint cuts the
    board: a part packed there would sit over nothing."""
    pcb = _board(
        tmp_path,
        '(footprint "MH" (layer "F.Cu") (at 10 10)\n'
        '  (property "Reference" "H1")\n'
        '  (fp_circle (center 0 0) (end 1 0) (stroke (width 0.05)) (layer "Edge.Cuts"))\n'
        '  (pad "" np_thru_hole circle (at 0 0) (size 2 2) (drill 2) (layers "*.Cu")))\n',
    )
    layout = read_layout(pcb)
    assert len(layout.outline) == 1 and len(layout.holes) == 1
    for x, y in layout.holes[0]:
        assert 0.999 < ((x - 10) ** 2 + (y + 10) ** 2) ** 0.5 < 1.003


def test_a_courtyard_that_does_not_close_is_no_courtyard(tmp_path):
    """pcbnew calls such a courtyard malformed and gives no outline for it;
    a box made from its lines anyway would be a guess."""
    pcb = _board(
        tmp_path,
        '(footprint "X" (layer "F.Cu") (at 5 5)\n'
        '  (property "Reference" "U1")\n'
        '  (fp_line (start -1 -1) (end 1 -1) (stroke (width 0.05)) (layer "F.CrtYd"))\n'
        '  (fp_line (start 1 -1) (end 1 1) (stroke (width 0.05)) (layer "F.CrtYd"))\n'
        '  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")))\n',
    )
    assert read_layout(pcb).parts["U1"]["box"] is None


# kforge refuses what it cannot read the way pcbnew does, rather than pack
# against a guess.

_PART = (
    '(footprint "X" (layer "F.Cu") (at 5 5{turn})\n'
    '  (property "Reference" "U1")\n'
    "{body}"
    '  (pad "1" smd {pad} (at 0 0{turn}) (size 1 1) (layers "F.Cu"){extra}))\n'
)


def _part(body="", pad="rect", extra="", turn=""):
    return _PART.format(body=body, pad=pad, extra=extra, turn=turn)


def test_a_pad_with_a_shape_for_each_layer_is_refused(tmp_path):
    pcb = _board(
        tmp_path,
        _part(
            extra='\n    (padstack (mode front_inner_back) (layer "B.Cu" (size 2 2)))'
        ),
    )
    with pytest.raises(ForgeError, match=r"U1 pad 1 has a padstack.*mode to normal"):
        read_layout(pcb)


def test_a_pad_whose_padstack_is_normal_is_read(tmp_path):
    pcb = _board(tmp_path, _part(extra="\n    (padstack (mode normal))"))
    assert read_layout(pcb).parts["U1"]["pads"][0]["box"] == [4.5, -5.5, 5.5, -4.5]


def test_a_via_with_a_size_for_each_layer_is_refused(tmp_path):
    pcb = _board(
        tmp_path,
        '(via (at 3 4) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu")\n'
        '  (padstack (mode front_inner_back) (layer "B.Cu" (size 0.4))))\n',
    )
    with pytest.raises(ForgeError, match=r"via at \(3 4\) has a padstack"):
        read_layout(pcb)


_ARC = "(arc (start 2 1) (mid 2.7 1.3) (end 3 2))"


def test_an_edge_cut_polygon_with_an_arc_among_its_points_is_refused(tmp_path):
    pcb = _board(
        tmp_path,
        f'(gr_poly (pts (xy 1 1) {_ARC} (xy 1 3)) (layer "Edge.Cuts"))\n',
    )
    with pytest.raises(
        ForgeError, match=r"the board: its gr_poly on Edge.Cuts has an arc"
    ):
        read_layout(pcb)


def test_a_courtyard_polygon_with_an_arc_among_its_points_is_refused(tmp_path):
    body = f'  (fp_poly (pts (xy -1 -1) {_ARC} (xy -1 1)) (layer "F.CrtYd"))\n'
    pcb = _board(tmp_path, _part(body=body))
    with pytest.raises(ForgeError, match=r"U1: its fp_poly on F.CrtYd has an arc"):
        read_layout(pcb)


def test_a_custom_pad_with_an_arc_among_its_points_is_refused(tmp_path):
    extra = (
        "\n    (options (clearance outline) (anchor rect))"
        f"\n    (primitives (gr_poly (pts (xy -1 -1) {_ARC} (xy -1 1))))"
    )
    pcb = _board(tmp_path, _part(pad="custom", extra=extra))
    with pytest.raises(ForgeError, match=r"U1 pad 1: its gr_poly has an arc"):
        read_layout(pcb)


def test_a_parts_keepout_with_an_arc_among_its_points_is_refused(tmp_path):
    pcb = _board(
        tmp_path,
        '(zone (net 0) (net_name "") (layers "F.Cu") (name "lens")\n'
        "  (keepout (tracks allowed) (vias allowed) (pads allowed)\n"
        "    (copperpour allowed) (footprints not_allowed))\n"
        f"  (polygon (pts (xy 1 1) {_ARC} (xy 1 3))))\n",
    )
    with pytest.raises(ForgeError, match=r"rule area lens: its polygon has an arc"):
        read_layout(pcb)


def test_a_rounded_edge_cut_rectangle_is_refused(tmp_path):
    pcb = _board(
        tmp_path,
        "(gr_rect (start 2 2) (end 6 6) (radius 1) (stroke (width 0.1))"
        ' (layer "Edge.Cuts"))\n',
    )
    with pytest.raises(ForgeError, match=r"the board: its Edge.Cuts rectangle"):
        read_layout(pcb)


def test_a_rounded_edge_cut_rectangle_in_a_part_is_refused(tmp_path):
    body = '  (fp_rect (start -3 -3) (end 3 3) (radius 0.5) (layer "Edge.Cuts"))\n'
    pcb = _board(tmp_path, _part(body=body))
    with pytest.raises(ForgeError, match=r"U1: its Edge.Cuts rectangle"):
        read_layout(pcb)


def test_a_courtyard_of_two_outlines_is_refused(tmp_path):
    body = (
        '  (fp_rect (start -2 -1) (end -0.5 1) (stroke (width 0.05)) (layer "F.CrtYd"))\n'
        '  (fp_rect (start 0.5 -1) (end 2 1) (stroke (width 0.05)) (layer "F.CrtYd"))\n'
    )
    pcb = _board(tmp_path, _part(body=body))
    with pytest.raises(ForgeError, match=r"U1: its courtyard is 2 separate outlines"):
        read_layout(pcb)


def test_a_chamfered_pad_square_on_is_boxed_as_its_rectangle(tmp_path):
    extra = "\n    (chamfer_ratio 0.25) (chamfer top_left bottom_right)"
    pcb = _board(tmp_path, _part(pad="chamfered_rect", extra=extra, turn=" 90"))
    part = read_layout(pcb).parts["U1"]
    assert part["pads"][0]["box"] == [4.5, -5.5, 5.5, -4.5]


def test_a_chamfered_pad_at_an_angle_is_refused(tmp_path):
    extra = "\n    (chamfer_ratio 0.25) (chamfer top_left bottom_right)"
    pcb = _board(tmp_path, _part(pad="chamfered_rect", extra=extra, turn=" 30"))
    with pytest.raises(ForgeError, match=r"U1 pad 1: a chamfered pad at 30 degrees"):
        read_layout(pcb)


def test_a_curve_on_the_board_edge_is_refused(tmp_path):
    """KiCad flattens a Bezier to a step count that depends on its arc
    error; kforge's fixed 32 steps could put a large edge curve tens of
    microns off, so an Edge.Cuts curve is refused, not guessed."""
    pcb = _board(
        tmp_path,
        "(gr_curve (pts (xy 2 2) (xy 8 0) (xy 12 4) (xy 18 2))"
        ' (stroke (width 0.1)) (layer "Edge.Cuts"))\n',
    )
    with pytest.raises(ForgeError, match=r"the board: its Edge.Cuts curve"):
        read_layout(pcb)
