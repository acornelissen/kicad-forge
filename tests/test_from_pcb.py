import dataclasses
import json
import math
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.model.from_pcb import load_pcb, load_project_rules

MINI = """(kicad_pcb (version 20241229) (generator "test")
  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (36 "B.SilkS" user))
  (footprint "Resistor_SMD:R_0603_1608Metric"
    (layer "F.Cu")
    (at 100 50 90)
    (property "Reference" "R1" (at 0 0 0))
    (property "Value" "10k" (at 0 0 0))
    (property "LCSC" "C25804" (at 0 0 0))
    (pad "1" smd roundrect (at -0.8 0) (size 0.8 0.9))
    (pad "2" smd roundrect (at 0.8 0) (size 0.8 0.9)))
  (footprint "MountingHole:M2"
    (layer "F.Cu") (at 5 5)
    (attr exclude_from_pos_files exclude_from_bom)
    (property "Reference" "H1" (at 0 0 0))
    (pad "" np_thru_hole circle (at 0 0) (size 2.2 2.2)
      (drill 2.2))))
"""


def test_parts_rotation_side_lands(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)
    d = load_pcb(p)
    r1 = d.parts["R1"]
    assert d.kind == "pcb"
    assert r1.footprint == "Resistor_SMD:R_0603_1608Metric"
    assert r1.rotation_deg == 90.0 and r1.side == "F"
    assert r1.lcsc == "C25804"
    assert [land.number for land in r1.lands] == ["1", "2"]
    assert r1.lands[0].size_x_mm == 0.8


def test_land_net_parsed(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "X" (layer "F.Cu") (at 0 0)\n'
        '    (property "Reference" "R1")\n'
        '    (pad "1" smd rect (at 0 0) (size 1 1) (net "/RD_C_ANODE"))\n'
        '    (pad "2" smd rect (at 1 0) (size 1 1))))\n'
    )
    lands = load_pcb(p).parts["R1"].lands
    assert lands[0].net == "/RD_C_ANODE"
    assert lands[1].net is None


def test_land_roundrect_rratio_parsed(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "X" (layer "F.Cu") (at 0 0)\n'
        '    (property "Reference" "C1")\n'
        '    (pad "1" smd roundrect (at 0 0) (size 1 1) (roundrect_rratio 0.25))\n'
        '    (pad "2" smd rect (at 1 0) (size 1 1))))\n'
    )
    lands = load_pcb(p).parts["C1"].lands
    assert lands[0].roundrect_rratio == 0.25
    assert lands[1].roundrect_rratio == 0.0


def test_land_own_clearance_parsed(tmp_path):
    """A pad's own clearance, which board route passes to the router."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "X" (layer "F.Cu") (at 0 0)\n'
        '    (property "Reference" "FID1")\n'
        '    (pad "" smd circle (at 0 0) (size 1 1) (clearance 0.6))\n'
        '    (pad "2" smd rect (at 1 0) (size 1 1))))\n'
    )
    lands = load_pcb(p).parts["FID1"].lands
    assert [land.clearance_mm for land in lands] == [0.6, 0.0]


def test_zone_outline_name_polygon_and_permissions(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal "Top"))\n'
        '  (zone (net "GND") (layer "F.Cu") (uuid "z1") (name "kforge:pour:GND")\n'
        "    (polygon (pts (xy 0 0) (xy 4 0) (xy 4 3)))\n"
        "    (polygon (pts (xy 1 1) (xy 2 1) (xy 2 2))))\n"
        '  (zone (layers "F.Cu" "B.Cu") (uuid "z2")\n'
        "    (keepout (tracks allowed) (vias not_allowed) (pads allowed)\n"
        "      (copperpour allowed) (footprints not_allowed))\n"
        "    (polygon (pts (xy 0 0) (xy 1 0) (xy 1 1)))))\n"
    )
    d = load_pcb(p)
    pour, area = d.zone_outlines
    assert pour.name == "kforge:pour:GND" and pour.forbids == frozenset()
    assert pour.outline == (
        ((0.0, 0.0), (4.0, 0.0), (4.0, 3.0)),
        ((1.0, 1.0), (2.0, 1.0), (2.0, 2.0)),
    )
    assert area.name == "" and area.forbids == {"vias", "footprints"}
    assert d.stackup.layer_names == {"F.Cu": "Top"}


def test_exclude_from_bom(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)
    d = load_pcb(p)
    assert d.parts["H1"].in_bom is False


def test_exclude_from_pos_files_parsed(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)
    d = load_pcb(p)
    assert d.parts["H1"].exclude_from_pos is True
    assert d.parts["R1"].exclude_from_pos is False


def test_stackup_copper_layers(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)
    assert load_pcb(p).stackup.copper_layers == ("F.Cu", "B.Cu")


def test_stackup_copper_finish_declared(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        "  (setup (stackup\n"
        '    (layer "F.Cu" (type "copper") (thickness 0.035))\n'
        '    (copper_finish "ENIG"))))\n'
    )
    assert load_pcb(p).stackup.copper_finish == "ENIG"


def test_stackup_copper_finish_missing_block(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)  # no (setup (stackup ...)) at all
    assert load_pcb(p).stackup.copper_finish is None


def test_stackup_copper_finish_missing_field(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (setup (stackup (layer "F.Cu" (type "copper"))))\n)'
    )
    assert load_pcb(p).stackup.copper_finish is None


def test_stackup_copper_thickness_per_layer(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        "  (setup (stackup\n"
        '    (layer "F.Cu" (type "copper") (thickness 0.035))\n'
        '    (layer "dielectric 1" (type "core") (thickness 1.51))\n'
        '    (layer "B.Cu" (type "copper") (thickness 0.018)))))\n'
    )
    thickness = load_pcb(p).stackup.copper_thickness_mm
    assert thickness == {"F.Cu": 0.035, "B.Cu": 0.018}


def test_stackup_copper_thickness_empty_without_stackup(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)
    assert load_pcb(p).stackup.copper_thickness_mm == {}


def test_board_thickness_declared(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        "(kicad_pcb (version 20241229)\n"
        "  (general (thickness 1.6))\n"
        '  (layers (0 "F.Cu" signal)))\n'
    )
    assert load_pcb(p).stackup.board_thickness_mm == 1.6


def test_board_thickness_missing_general_block(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)  # no (general ...) block at all
    assert load_pcb(p).stackup.board_thickness_mm is None


def test_part_absolute_position(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)
    r1 = load_pcb(p).parts["R1"]
    assert r1.x_mm == 100.0 and r1.y_mm == 50.0


def test_board_outline_from_gr_lines(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (gr_line (start 0 0) (end 100 0) (layer "Edge.Cuts"))\n'
        '  (gr_line (start 100 0) (end 100 80) (layer "Edge.Cuts"))\n'
        '  (gr_line (start 100 80) (end 0 80) (layer "Edge.Cuts"))\n'
        '  (gr_line (start 0 80) (end 0 0) (layer "Edge.Cuts")))\n'
    )
    outline = load_pcb(p).outline
    assert outline is not None
    assert (outline.min_x_mm, outline.min_y_mm) == (0.0, 0.0)
    assert (outline.max_x_mm, outline.max_y_mm) == (100.0, 80.0)


def test_board_outline_from_gr_rect(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts")))\n'
    )
    outline = load_pcb(p).outline
    assert outline is not None
    assert (outline.min_x_mm, outline.min_y_mm) == (0.0, 0.0)
    assert (outline.max_x_mm, outline.max_y_mm) == (50.0, 40.0)


def test_board_outline_from_gr_circle(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (gr_circle (center 50 40) (end 50 0) (layer "Edge.Cuts")))\n'
    )
    outline = load_pcb(p).outline
    assert outline is not None
    assert (outline.min_x_mm, outline.min_y_mm) == (10.0, 0.0)
    assert (outline.max_x_mm, outline.max_y_mm) == (90.0, 80.0)


def test_board_outline_ignores_other_layers(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (gr_line (start 0 0) (end 200 200) (layer "F.SilkS")))\n'
    )
    assert load_pcb(p).outline is None


def test_board_outline_none_when_no_edge_cuts(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)
    assert load_pcb(p).outline is None


def test_vias_parsed(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (via (at 10 20) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu")))\n'
    )
    vias = load_pcb(p).vias
    assert len(vias) == 1
    assert (vias[0].x_mm, vias[0].y_mm, vias[0].drill_mm) == (10.0, 20.0, 0.3)
    assert (vias[0].kind, vias[0].top_layer, vias[0].bottom_layer) == (
        "through",
        "F.Cu",
        "B.Cu",
    )
    assert not vias[0].laser


def test_via_kind_and_span_parsed(tmp_path):
    """KiCad 10 names a via's type as a bare word after the head, as
    pcbnew's SaveBoard writes it: nothing for a through via, then micro,
    blind or buried. A laser microvia and a through via are drilled by
    different machines to different limits, so a gate has to tell them
    apart."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (via micro (at 1 0) (size 0.3) (drill 0.1) (layers "F.Cu" "In1.Cu"))\n'
        '  (via blind (at 2 0) (size 0.4) (drill 0.15) (layers "F.Cu" "In2.Cu"))\n'
        '  (via buried (at 3 0) (size 0.4) (drill 0.15) (layers "In1.Cu" "In2.Cu"))\n'
        ")\n"
    )
    got = [(v.kind, v.top_layer, v.bottom_layer, v.laser) for v in load_pcb(p).vias]
    assert got == [
        ("micro", "F.Cu", "In1.Cu", True),
        ("blind", "F.Cu", "In2.Cu", False),
        ("buried", "In1.Cu", "In2.Cu", False),
    ]
    assert [v.size_mm for v in load_pcb(p).vias] == [0.3, 0.4, 0.4]


def test_via_protection_declared_true_when_plugged_and_capped(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        "  (setup (plugging (front yes) (back yes)) (capping yes)))\n"
    )
    assert load_pcb(p).via_protection_declared is True


def test_via_protection_declared_false_when_absent(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MINI)
    assert load_pcb(p).via_protection_declared is False


def test_tracks_parsed(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        "  (segment (start 0 0) (end 10 0) (width 0.5)\n"
        '    (layer "F.Cu") (net "+12V")))\n'
    )
    tracks = load_pcb(p).tracks
    assert len(tracks) == 1
    t = tracks[0]
    assert (t.start_x_mm, t.start_y_mm, t.end_x_mm, t.end_y_mm) == (0.0, 0.0, 10.0, 0.0)
    assert t.width_mm == 0.5 and t.layer == "F.Cu" and t.net == "+12V"


def test_via_protection_declared_false_when_partial(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        "  (setup (plugging (front yes) (back no)) (capping yes)))\n"
    )
    assert load_pcb(p).via_protection_declared is False


def test_project_rules(tmp_path):
    pro = tmp_path / "b.kicad_pro"
    pro.write_text(
        json.dumps(
            {
                "board": {
                    "design_settings": {
                        "rules": {
                            "min_connection": 0.25,
                            "min_track_width": 0.2,
                            "use_height_for_length_calcs": False,
                        },
                        "rule_severities": {"silk_over_copper": "warning"},
                    }
                }
            }
        )
    )
    rules, sev = load_project_rules(pro)
    assert rules["min_connection"] == 0.25
    assert "use_height_for_length_calcs" not in rules  # floats only
    assert sev["silk_over_copper"] == "warning"


def test_sibling_pro_merged(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(MINI)
    (tmp_path / "b.kicad_pro").write_text(
        json.dumps(
            {
                "board": {
                    "design_settings": {
                        "rules": {"min_connection": 0.25},
                        "rule_severities": {},
                    }
                }
            }
        )
    )
    d = load_pcb(tmp_path / "b.kicad_pcb")
    assert d.rules["min_connection"] == 0.25


@pytest.mark.corpus
def test_corpus_t45(t45):
    d = load_pcb(t45 / "EnlargerTimerv6.0.kicad_pcb")
    assert len(d.parts) > 40
    assert d.rules["min_connection"] == 0.25  # known T45 v6 value
    assert d.rules["min_hole_to_hole"] == 0.5
    u1 = d.parts.get("U1")
    assert u1 is not None and u1.lands


DRAWN = """(kicad_pcb (version 20241229) (generator "test")
  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (39 "User.3" user))
  (gr_rect (start 0 0) (end 12.5 2.5) (stroke (width 0.1) (type solid))
    (fill yes) (layer "User.3"))
  (gr_line (start 0 0) (end 5 0) (stroke (width 0.1) (type solid)) (layer "B.Cu"))
  (footprint "lib:FPC_Fingers"
    (layer "F.Cu") (at 10 10)
    (property "Reference" "P1" (at 0 0 0))
    (fp_rect (start -6.25 0) (end 6.25 2.5) (stroke (width 0.1) (type solid))
      (fill no) (layer "User.3"))
    (fp_poly (pts (xy 0 0) (xy 1 0) (xy 1 1)) (fill solid) (layer "F.Cu"))
    (pad "1" smd rect (at 0 0) (size 0.3 0.8) (layers "F.Cu" "F.Mask"))
    (pad "2" thru_hole circle (at 1 0) (size 1 1) (drill 0.5)
      (layers "*.Cu" "*.Mask"))))
"""


def test_drawings_carry_layer_fill_and_owner(tmp_path):
    """A stiffener can be drawn on the board or in a footprint; JLCPCB wants
    it filled. KiCad 10 writes (fill yes), older files (fill solid)."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(DRAWN)
    d = load_pcb(p)
    got = sorted((g.layer, g.kind, g.filled, g.ref) for g in d.graphics)
    assert got == [
        ("B.Cu", "line", False, ""),
        ("F.Cu", "poly", True, "P1"),
        ("User.3", "rect", False, "P1"),
        ("User.3", "rect", True, ""),
    ]


def test_pad_layers_parsed(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(DRAWN)
    lands = load_pcb(p).parts["P1"].lands
    assert [land.layers for land in lands] == [("F.Cu", "F.Mask"), ("*.Cu", "*.Mask")]


MODELLED = """(kicad_pcb (version 20241229) (generator "test")
  (layers (0 "F.Cu" signal) (2 "B.Cu" signal))
  (footprint "lib:L_3015"
    (layer "F.Cu") (at 10 10)
    (property "Reference" "L1" (at 0 0 0))
    (model "${KIPRJMOD}/../lib/x.3dshapes/L_3015.wrl"
      (offset (xyz 0 0 0)) (scale (xyz 1 1 0.5)) (rotate (xyz 0 0 0))))
  (footprint "lib:R_0402"
    (layer "F.Cu") (at 20 10)
    (property "Reference" "R1" (at 0 0 0))
    (model "${KICAD10_3DMODEL_DIR}/Resistor_SMD.3dshapes/R_0402_1005Metric.step"))
  (footprint "lib:TestPoint"
    (layer "F.Cu") (at 30 10)
    (property "Reference" "TP1" (at 0 0 0))))
"""


def test_models_carry_path_and_scale(tmp_path):
    """KiCad's STEP export ignores a model's scale, so a wrong-height model
    scaled in its footprint is right only in the 3D viewer. An absent
    (scale ...) is 1 on every axis."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(MODELLED)
    parts = load_pcb(p).parts
    (l1,) = parts["L1"].models
    assert l1.path.endswith("L_3015.wrl") and l1.scale == (1.0, 1.0, 0.5)
    assert parts["R1"].models[0].scale == (1.0, 1.0, 1.0)
    assert parts["TP1"].models == ()


@pytest.mark.parametrize("reverse", [False, True])
def test_an_arc_s_outline_box_reaches_its_furthest_point(tmp_path, reverse):
    """A round board's outline bounding box came from each arc's start, mid
    and end only. An arc across the top whose sampled points miss its
    highest one made the box 1.6 mm short, and PCB-OUTLINE put parts that
    sit on the board outside it."""
    # A circle of radius 17 about (37, 37), drawn as two arcs whose ends and
    # mids all avoid the topmost point (37, 20).
    import math

    def at(deg):
        a = math.radians(deg)
        return f"{37 + 17 * math.cos(a):.4f} {37 - 17 * math.sin(a):.4f}"

    arcs = [(10, 60, 110), (110, 240, 370)]
    if reverse:  # the same circle drawn clockwise
        arcs = [(e, m, s) for s, m, e in arcs]
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal) (25 "Edge.Cuts" user))\n'
        + "".join(
            f'  (gr_arc (start {at(s)}) (mid {at(m)}) (end {at(e)}) (layer "Edge.Cuts"))\n'
            for s, m, e in arcs
        )
        + ")\n"
    )
    o = load_pcb(p).outline
    assert o is not None
    assert (o.min_x_mm, o.min_y_mm, o.max_x_mm, o.max_y_mm) == pytest.approx(
        (20.0, 20.0, 54.0, 54.0), abs=1e-3
    )


# --- references that are not one-to-one


def _fp(ref, x, attr="smd", pad=True) -> str:
    reference = f'(property "Reference" "{ref}")' if ref is not None else ""
    pads = '(pad "1" smd rect (at 0 0) (size 1 1))' if pad else ""
    return f'(footprint "X" (layer "F.Cu") (at {x} 0) (attr {attr}) {reference} {pads})'


def _board(tmp_path, *footprints):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)) '
        + " ".join(footprints)
        + ")"
    )
    return p


def test_two_parts_with_one_reference_are_refused(tmp_path):
    """One would overwrite the other, and the BOM and placement file would
    each be a part short with nothing to say so."""
    pcb = _board(tmp_path, _fp("R1", 10), _fp("R1", 20), _fp("R2", 30))
    with pytest.raises(ForgeError, match=r"2 footprints are both R1") as e:
        load_pcb(pcb)
    assert "(10, 0)" in str(e.value) and "(20, 0)" in str(e.value)


def test_a_repeat_is_refused_when_only_one_of_the_pair_is_fitted(tmp_path):
    unfitted = "exclude_from_pos_files exclude_from_bom"
    pcb = _board(tmp_path, _fp("R1", 10), _fp("R1", 20, attr=unfitted))
    with pytest.raises(ForgeError, match="both R1"):
        load_pcb(pcb)


def test_unannotated_mechanical_footprints_are_all_kept(tmp_path):
    """Two mounting holes both still called REF**, neither bought nor
    placed. Real boards have these; dropping one would hide its hole from
    every check that measures holes."""
    unfitted = "exclude_from_pos_files exclude_from_bom"
    pcb = _board(
        tmp_path,
        _fp("REF**", 5, attr=unfitted),
        _fp("REF**", 45, attr=unfitted),
        _fp("REF**", 85, attr="board_only exclude_from_pos_files"),
        _fp("R1", 20),
    )
    parts = load_pcb(pcb).parts
    assert sorted(parts) == ["R1", "REF**", "REF**#2", "REF**#3"]
    assert [parts[k].x_mm for k in ("REF**", "REF**#2", "REF**#3")] == [5, 45, 85]
    # Each keeps the reference the board gives it.
    assert {parts[k].ref for k in ("REF**", "REF**#2", "REF**#3")} == {"REF**"}


def test_a_footprint_with_pads_and_no_reference_is_refused(tmp_path):
    pcb = _board(tmp_path, _fp("R1", 10), _fp(None, 20))
    with pytest.raises(ForgeError, match=r"at \(20, 0\) has pads and no reference"):
        load_pcb(pcb)


def test_a_drawing_with_no_pads_needs_no_reference(tmp_path):
    pcb = _board(tmp_path, _fp("R1", 10), _fp(None, 20, pad=False))
    assert sorted(load_pcb(pcb).parts) == ["R1"]


# --- KiCad 9 and 10 files, and nothing older

KICAD9 = """(kicad_pcb (version 20241229) (generator "pcbnew")
  (layers (0 "F.Cu" signal) (2 "B.Cu" signal))
  (net 0 "")
  (net 1 "GND")
  (net 2 "/3.3V")
  (footprint "R_0603" (layer "F.Cu") (at 10 10)
    (property "Reference" "R1")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (net 2 "/3.3V"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (net 1 "GND"))
    (pad "3" smd rect (at 0 1) (size 0.8 0.9) (net 0 "")))
  (segment (start 0 0) (end 10 0) (width 0.2) (layer "F.Cu") (net 1))
  (segment (start 0 5) (end 10 5) (width 0.2) (layer "F.Cu") (net 2))
  (segment (start 0 9) (end 10 9) (width 0.2) (layer "F.Cu") (net 0))
)
"""


def test_kicad_9_names_a_net_by_number_and_the_name_is_looked_up(tmp_path):
    """KiCad 9 writes (net 2 "/3.3V") on a pad and (net 2) on a track. Read
    as its first atom, every net was a number: PCB-PLANE called every GND
    track foreign and the ampacity check found no copper on any net."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(KICAD9)
    design = load_pcb(p)
    lands = {land.number: land.net for land in design.parts["R1"].lands}
    assert lands == {"1": "/3.3V", "2": "GND", "3": None}
    assert [t.net for t in design.tracks] == ["GND", "/3.3V", None]


def test_kicad_10_names_a_net_directly_even_when_the_name_is_a_number(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20260206) (layers (0 "F.Cu" signal))\n'
        '  (footprint "X" (layer "F.Cu") (at 0 0) (property "Reference" "R1")\n'
        '    (pad "1" smd rect (at 0 0) (size 1 1) (net "GND"))\n'
        '    (pad "2" smd rect (at 2 0) (size 1 1) (net "3")))\n'
        '  (segment (start 0 0) (end 9 0) (width 0.2) (layer "F.Cu") (net "3")))\n'
    )
    design = load_pcb(p)
    assert [land.net for land in design.parts["R1"].lands] == ["GND", "3"]
    assert design.tracks[0].net == "3"


@pytest.mark.parametrize(
    ("version", "kicad"), [("20240108", "8"), ("20221018", "7"), ("20211014", "6")]
)
def test_a_board_older_than_kicad_9_is_refused_by_name(tmp_path, version, kicad):
    """KiCad 7 keeps a reference in (fp_text reference ...), so no part
    loaded and board fab shipped gerbers with no BOM. Refuse what kforge
    does not read, and say which version the file is."""
    p = tmp_path / "old.kicad_pcb"
    p.write_text(f'(kicad_pcb (version {version}) (layers (0 "F.Cu" signal)))')
    with pytest.raises(ForgeError, match=rf"file version {version}") as e:
        load_pcb(p)
    assert "KiCad 9, 10 or 11" in str(e.value)


# --- arc tracks

# As pcbnew 10.0.3 writes them: one straight track and one curved.
WITH_ARC = """(kicad_pcb (version 20260206) (layers (0 "F.Cu" signal))
  (segment (start 0 0) (end 5 0) (width 0.2) (layer "F.Cu") (net "SIG")
    (uuid "d75405f1-2962-4bb4-83bb-034039e65126"))
  (arc (start 10 10) (mid 12 11) (end 13 13) (width 0.03) (layer "F.Cu")
    (net "SIG") (uuid "201b4f2b-2bc3-4078-ae5c-418cb9c21e7a"))
)
"""


def test_a_curved_track_is_a_track(tmp_path):
    """Only (segment ...) was read. A 0.03 mm arc beside a 0.2 mm track
    loaded as one track, so FAB-DFM's narrowest track, PCB-PLANE's
    foreign-net check and FAB-FLEX's layer check never saw it."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(WITH_ARC)
    straight, curved = load_pcb(p).tracks
    assert (straight.width_mm, straight.mid_x_mm) == (0.2, None)
    assert (curved.width_mm, curved.layer, curved.net) == (0.03, "F.Cu", "SIG")
    assert (curved.start_x_mm, curved.start_y_mm) == (10, 10)
    assert (curved.mid_x_mm, curved.mid_y_mm) == (12, 11)
    assert (curved.end_x_mm, curved.end_y_mm) == (13, 13)


def test_the_narrowest_track_can_be_a_curved_one(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(WITH_ARC)
    assert min(t.width_mm for t in load_pcb(p).tracks) == 0.03


def test_a_curved_track_is_walked_through_its_middle(tmp_path):
    """Copper is where the arc runs, not along the straight line between
    its ends: (12, 11) is on this one, the chord's midpoint is not."""
    from kforge.model.ampacity import _on_net_copper

    p = tmp_path / "b.kicad_pcb"
    p.write_text(WITH_ARC)
    design = load_pcb(p)
    assert _on_net_copper(design, "F.Cu", "SIG", 12.0, 11.0)
    assert not _on_net_copper(design, "F.Cu", "SIG", 11.5, 11.5)
    assert _on_net_copper(design, "F.Cu", "SIG", 2.5, 0.0)


def test_a_footprints_lock_is_read(tmp_path):
    # As pcbnew 10.0.3 writes it: (locked yes) as the footprint's first child.
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20260206) (layers (0 "F.Cu" signal))'
        ' (footprint "R" (locked yes) (layer "F.Cu") (at 0 0)'
        '  (property "Reference" "R1") (pad "1" smd rect (at 0 0) (size 1 1)))'
        ' (footprint "R" (layer "F.Cu") (at 5 0)'
        '  (property "Reference" "R2") (pad "1" smd rect (at 0 0) (size 1 1))))'
    )
    parts = load_pcb(p).parts
    assert parts["R1"].locked is True and parts["R2"].locked is False


# A board whose whole outline is a mechanical footprint, rotated a quarter
# turn: a 20 x 10 mm rectangle in its own frame, plus a slot drawn as a line.
OUTLINE_FOOTPRINT = """(kicad_pcb (version 20241229) (generator "test")
  (layers (0 "F.Cu" signal) (25 "Edge.Cuts" user))
  (footprint "Board:Outline"
    (layer "F.Cu")
    (at 50 40 90)
    (attr board_only exclude_from_pos_files exclude_from_bom)
    (property "Reference" "BRD1" (at 0 0 0))
    (fp_rect (start -10 -5) (end 10 5) (layer "Edge.Cuts"))
    (fp_line (start 0 -2) (end 6 -2) (layer "Edge.Cuts"))
    (fp_line (start 0 -2) (end 6 -2) (layer "F.SilkS"))))
"""


def test_edge_cuts_drawn_in_a_footprint_are_board_edges(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(OUTLINE_FOOTPRINT)
    d = load_pcb(p)
    # A quarter turn makes the 20 x 10 rectangle 10 wide and 20 tall.
    o = d.outline
    assert o is not None
    assert (o.min_x_mm, o.min_y_mm, o.max_x_mm, o.max_y_mm) == pytest.approx(
        (45, 30, 55, 50)
    )
    # Four sides of the rectangle and the slot; the silkscreen line is not
    # an edge.
    assert len(d.edge_segments) == 5
    slot = d.edge_segments[0]
    # (0, -2) to (6, -2) turned 90 degrees (KiCad's angle is clockwise on
    # screen, y down): to (48, 40) and (48, 34).
    assert (slot.x1_mm, slot.y1_mm, slot.x2_mm, slot.y2_mm) == pytest.approx(
        (48, 40, 48, 34)
    )


# --- KiCad 11 files

KICAD11 = Path(__file__).parent / "fixtures" / "kicad11"


def _same_design(a, b):
    """Two Designs, field for field, except where each was read from. A
    courtyard, and the drawings, are sets of lines: KiCad 11 saves a
    footprint's drawings in another order."""
    da, db = dataclasses.asdict(a), dataclasses.asdict(b)
    for d in (da, db):
        d.pop("source")
        d["graphics"] = sorted(d["graphics"], key=repr)
        for part in d["parts"].values():
            part["courtyard"] = sorted(part["courtyard"])
    return da, db


def test_a_kicad_11_board_reads_as_the_kicad_10_board_it_was_saved_from():
    """KiCad 11 writes a footprint's place as (transform (translate X Y)
    (rotate R) (scale 1 1)), not (at X Y R). Read as before, every part of
    an 11 board sat at (0, 0), unturned: PCB-OUTLINE, PCB-BODY, FAB-PANEL and
    PCB-ESCAPE all failed the worked example on it. placed-10 is a board
    pcbnew 10 saved (mkfix.py); placed-11 is the same board after
    `kicad-cli pcb upgrade` of 11.0.0-rc1. One part is on the back and
    turned 30 degrees, and draws on Edge.Cuts."""
    old = load_pcb(KICAD11 / "placed-10.kicad_pcb")
    new = load_pcb(KICAD11 / "placed-11.kicad_pcb")
    assert (new.parts["J1"].x_mm, new.parts["J1"].y_mm) == (30.5, 12.25)
    assert new.parts["J1"].rotation_deg == 30.0 and new.parts["J1"].side == "B"
    assert new.parts["R1"].rotation_deg == 90.0
    da, db = _same_design(old, new)
    assert da == db


def _scaled(tmp_path, scale: str):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20261031) (layers (0 "F.Cu" signal))\n'
        '  (footprint "X" (layer "F.Cu")\n'
        f"    (transform (translate 5 6) (rotate 45) (scale {scale}))\n"
        '    (property "Reference" "R1")\n'
        '    (pad "1" smd rect (at 0 0) (size 1 1) (net "GND"))))\n'
    )
    return p


def test_a_kicad_11_transform_places_the_part(tmp_path):
    part = load_pcb(_scaled(tmp_path, "1 1")).parts["R1"]
    assert (part.x_mm, part.y_mm, part.rotation_deg) == (5.0, 6.0, 45.0)


def test_a_footprint_scaled_by_kicad_11_is_refused(tmp_path):
    """Every footprint KiCad 11 saved for these boards carries (scale 1 1).
    One scaled any other way is drawn at a size kforge does not compute,
    so the board is refused rather than measured wrong."""
    with pytest.raises(ForgeError, match=r"R1.*scale"):
        load_pcb(_scaled(tmp_path, "1 -1"))


def test_a_footprints_zones_read_in_board_coordinates_from_kicad_10_and_11():
    """KiCad 11 (board files from 20260616) writes a footprint's zone
    outlines in the footprint's own frame; KiCad 10 wrote them on the
    board. Read as board points, U1's keepout on an 11 board sat by the
    board's origin. zones-10 is a board pcbnew 10 saved (mkzones.py), U1
    turned 30 and U2 on the back turned 90, each owning a keepout and a
    filled copper zone; zones-11 is it after `kicad-cli pcb upgrade` of
    11.0.0-rc1. Fills stay on the board's frame in both."""
    old = load_pcb(KICAD11 / "zones-10.kicad_pcb")
    new = load_pcb(KICAD11 / "zones-11.kicad_pcb")
    u1, u2 = new.rule_areas
    assert (u1.ref, u2.ref) == ("U1", "U2")
    assert u1.points[0] == pytest.approx((20.366025, 13.633975), abs=1e-5)
    flat = [v for p in u2.points for v in p]
    assert flat == pytest.approx([41, 24, 41, 21, 38, 21, 38, 24])
    for a, b in zip(old.rule_areas, new.rule_areas, strict=True):
        assert (a.ref, a.layers, a.forbids) == (b.ref, b.layers, b.forbids)
        assert [v for p in b.points for v in p] == pytest.approx(
            [v for p in a.points for v in p], abs=2e-6
        )


# --- solder mask and via tenting


def _masked(tmp_path, body: str, version: str = "20260206"):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        f'(kicad_pcb (version {version}) (layers (0 "F.Cu" signal))\n{body})\n'
    )
    return load_pcb(p)


def test_mask_margins_are_read_from_pad_footprint_and_board(tmp_path):
    """As pcbnew 10 writes them (setting each through its API and saving):
    the board's in setup, a footprint's beside its pads, a pad's inside it."""
    d = _masked(
        tmp_path,
        "  (setup (pad_to_mask_clearance 0.05))\n"
        '  (footprint "X" (layer "F.Cu") (at 10 10)\n'
        '    (property "Reference" "U1")\n'
        "    (solder_mask_margin 0.1)\n"
        '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask"))\n'
        '    (pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu" "F.Mask")\n'
        "      (solder_mask_margin 0.2)))\n",
    )
    assert d.mask_expansion_mm == 0.05
    part = d.parts["U1"]
    assert part.mask_margin_mm == 0.1
    assert [land.mask_margin_mm for land in part.lands] == [None, 0.2]


def test_a_board_without_mask_settings_reads_kicad_s_defaults(tmp_path):
    d = _masked(tmp_path, "")
    assert (d.mask_expansion_mm, d.tent_front, d.tent_back) == (0.0, True, True)


def test_via_tenting_is_read_as_kicad_10_writes_it(tmp_path):
    """pcbnew 10, a via's front and back tenting set through its API and
    saved: (tenting (front no) (back none)), none meaning the board's."""
    d = _masked(
        tmp_path,
        "  (setup (tenting (front yes) (back no)))\n"
        "  (via (at 1 1) (size 0.6) (drill 0.3) (layers F.Cu B.Cu)"
        " (tenting (front no) (back none)))\n"
        "  (via (at 2 1) (size 0.6) (drill 0.3) (layers F.Cu B.Cu)"
        " (tenting (front yes) (back yes)))\n"
        "  (via (at 3 1) (size 0.6) (drill 0.3) (layers F.Cu B.Cu))\n",
    )
    assert (d.tent_front, d.tent_back) == (True, False)
    assert [(v.tented_front, v.tented_back) for v in d.vias] == [
        (False, None),
        (True, True),
        (None, None),
    ]


def test_kicad_9_tenting_lists_the_sides_it_tents(tmp_path):
    """KiCad 9 wrote (tenting front back). pcbnew 10 loads a board's
    (tenting front) as front tented, back not, and a via's (tenting back)
    as back tented and front the board's (checked by loading both)."""
    d = _masked(
        tmp_path,
        "  (setup (tenting front))\n"
        "  (via (at 1 1) (size 0.6) (drill 0.3) (layers F.Cu B.Cu) (tenting back))\n",
        version="20241229",
    )
    assert (d.tent_front, d.tent_back) == (True, False)
    assert (d.vias[0].tented_front, d.vias[0].tented_back) == (None, True)


def test_a_footprint_s_drawing_is_read_on_the_board_with_its_width(tmp_path):
    d = _masked(
        tmp_path,
        '  (footprint "X" (layer "F.Cu") (at 10 10 90)\n'
        '    (property "Reference" "G1")\n'
        '    (fp_line (start 1 0) (end 2 0) (stroke (width 0.15)) (layer "F.Mask")))\n'
        "  (gr_circle (center 0 0) (end 1 0) (stroke (width 0.1)) (fill yes)"
        ' (layer "B.Mask"))\n',
    )
    line = next(g for g in d.graphics if g.ref == "G1")
    # Turned 90 (clockwise on screen, y down): (1, 0) goes to (10, 9).
    assert line.points == pytest.approx([(10, 9), (10, 8)])
    assert line.width_mm == 0.15
    circle = next(g for g in d.graphics if g.kind == "circle")
    assert circle.filled
    assert circle.points[0] == pytest.approx(circle.points[-1])
    # Flattened within GRAPHIC_SAGITTA_MM of the true circle.
    assert all(abs(math.hypot(x, y) - 1) < 1e-9 for x, y in circle.points)
