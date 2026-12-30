import math
from dataclasses import replace
from pathlib import Path

import pytest

from kforge.model import Design, Land, Part, Via
from kforge.model.from_pcb import load_pcb
from kforge.model.vias import absolute_pad_center, vias_in_pads, vias_touching_pads


def _land(x, y, sx, sy, drill=0.0, rotation=0.0):
    # rotation: the pad's angle as a board file stores it, its part's
    # angle included (KiCad writes a 90 degree part's pads at 90).
    return Land(
        number="1",
        x_mm=x,
        y_mm=y,
        size_x_mm=sx,
        size_y_mm=sy,
        shape="rect",
        drill_mm=drill,
        rotation_deg=rotation,
    )


def test_absolute_pad_center_no_rotation():
    part = Part(ref="R1", x_mm=10.0, y_mm=20.0, rotation_deg=0.0)
    land = _land(1.0, 0.0, 0.8, 0.8)
    assert absolute_pad_center(part, land) == (11.0, 20.0)


def test_absolute_pad_center_90_degrees():
    # +90 turns a pad offset clockwise in the board file's Y-down frame,
    # so a pad 1mm to the footprint's right lands 1mm *above* the origin,
    # not below it. This case asserted 21.0 until the sign was fixed.
    part = Part(ref="R1", x_mm=10.0, y_mm=20.0, rotation_deg=90.0)
    land = _land(1.0, 0.0, 0.8, 0.8)
    x, y = absolute_pad_center(part, land)
    assert round(x, 6) == 10.0
    assert round(y, 6) == 19.0


def test_absolute_pad_center_180_degrees():
    part = Part(ref="R1", x_mm=10.0, y_mm=20.0, rotation_deg=180.0)
    land = _land(1.0, 0.0, 0.8, 0.8)
    x, y = absolute_pad_center(part, land)
    assert round(x, 6) == 9.0
    assert round(y, 6) == 20.0


def _design(parts, vias):
    return Design(source=Path("x"), kind="pcb", parts=parts, vias=vias)


def test_via_inside_smd_pad_is_a_hit():
    part = Part(
        ref="U2",
        x_mm=67.4,
        y_mm=54.5,
        rotation_deg=0.0,
        lands=(_land(-0.95, 0.0, 1.0, 1.45),),
    )
    design = _design({"U2": part}, (Via(x_mm=66.45, y_mm=54.5, drill_mm=0.3),))
    assert vias_in_pads(design) == (("U2", "1"),)


def test_via_outside_pad_is_not_a_hit():
    part = Part(
        ref="U2",
        x_mm=67.4,
        y_mm=54.5,
        rotation_deg=0.0,
        lands=(_land(-0.95, 0.0, 1.0, 1.45),),
    )
    design = _design({"U2": part}, (Via(x_mm=90.0, y_mm=54.5, drill_mm=0.3),))
    assert vias_in_pads(design) == ()


def test_through_hole_pad_is_never_a_hit():
    # A pad with its own drill is through-hole, not SMD - via-in-pad is an
    # SMD phenomenon; a via near a THT pad's own hole is a different thing.
    part = Part(
        ref="H1",
        x_mm=0.0,
        y_mm=0.0,
        rotation_deg=0.0,
        lands=(_land(0.0, 0.0, 2.2, 2.2, drill=2.2),),
    )
    design = _design({"H1": part}, (Via(x_mm=0.0, y_mm=0.0, drill_mm=0.3),))
    assert vias_in_pads(design) == ()


def test_no_vias_no_hits():
    part = Part(ref="U2", x_mm=0.0, y_mm=0.0, lands=(_land(0.0, 0.0, 1.0, 1.0),))
    assert vias_in_pads(_design({"U2": part}, ())) == ()


def test_rotated_pad_box_swaps_axes():
    # D133 on the real L45 board: 90deg rotation, a 2.5x1.8mm roundrect
    # pad. A via 1.25mm away on the local-X axis becomes a via 1.25mm
    # away on the BOARD-Y axis after rotation - inside the unrotated
    # 2.5-wide box (a false positive) but outside the correctly-swapped
    # 1.8-wide one. Verified against the real board via pcbnew directly:
    # this via is NOT a genuine via-in-pad hit.
    part = Part(
        ref="D133",
        x_mm=59.795,
        y_mm=95.015,
        rotation_deg=90.0,
        lands=(
            _land(-2.0, 0.0, 2.5, 1.8, rotation=90.0),
            _land(2.0, 0.0, 2.5, 1.8, rotation=90.0),
        ),
    )
    design = _design({"D133": part}, (Via(x_mm=61.045, y_mm=93.015, drill_mm=0.4),))
    assert vias_in_pads(design) == ()


def _c1(shape="rect"):
    # A 1.0 x 1.45 mm pad centred at (10, 10).
    land = Land(
        number="2", x_mm=0.0, y_mm=0.0, size_x_mm=1.0, size_y_mm=1.45, shape=shape
    )
    return {"C1": Part(ref="C1", x_mm=10.0, y_mm=10.0, rotation_deg=0.0, lands=(land,))}


def test_via_ring_over_a_pad_edge_is_touching():
    """dyad.ink main, 2026-10-04: stitch kept the 0.2 mm hole 0.05 mm clear
    of C8's pad, so its 0.4 mm ring lapped 0.004 mm onto the pad. With the
    hole outside the pad, vias_in_pads says nothing; tented, the pad's mask
    aperture still opens onto the ring and leaves the hole under a sliver
    of mask narrower than the fab's registration tolerance."""
    via = Via(x_mm=10.5 + 0.196, y_mm=10.0, drill_mm=0.2, size_mm=0.4)
    design = _design(_c1(), (via,))
    assert vias_in_pads(design) == ()
    assert vias_touching_pads(design) == (("C1", "2"),)


def test_via_ring_clear_of_a_pad_is_not_touching():
    via = Via(x_mm=10.5 + 0.25, y_mm=10.0, drill_mm=0.2, size_mm=0.4)
    assert vias_touching_pads(_design(_c1(), (via,))) == ()


def test_via_ring_near_a_pad_corner_measures_to_the_corner():
    # 0.15 mm out from both edges is 0.21 mm from the corner: clear of a
    # 0.2 mm ring, though inside the box grown by 0.2 on each side.
    via = Via(x_mm=10.65, y_mm=10.875, drill_mm=0.2, size_mm=0.4)
    assert vias_touching_pads(_design(_c1(), (via,))) == ()


def test_via_in_pad_is_not_also_touching():
    via = Via(x_mm=10.0, y_mm=10.0, drill_mm=0.2, size_mm=0.4)
    design = _design(_c1(), (via,))
    assert vias_in_pads(design) == (("C1", "2"),)
    assert vias_touching_pads(design) == ()


def test_round_pad_measures_from_its_centre():
    # A 1.0 mm circle: 0.6 mm diagonal offset is 0.849 from the centre,
    # 0.349 from the copper, clear of the ring though inside the box.
    land = Land(
        number="1", x_mm=0.0, y_mm=0.0, size_x_mm=1.0, size_y_mm=1.0, shape="circle"
    )
    parts = {"TP1": Part(ref="TP1", x_mm=0.0, y_mm=0.0, lands=(land,))}
    via = Via(x_mm=0.6, y_mm=0.6, drill_mm=0.2, size_mm=0.4)
    assert vias_touching_pads(_design(parts, (via,))) == ()


def _test_point(d=1.5):
    land = Land(
        number="1", x_mm=0.0, y_mm=0.0, size_x_mm=d, size_y_mm=d, shape="circle"
    )
    return {"J8": Part(ref="J8", x_mm=0.0, y_mm=0.0, lands=(land,))}


def test_via_in_a_round_pads_corner_box_is_not_in_the_pad():
    """ICARUS main, routed by the grid router 2026-12-26: a 0.45 mm via
    1.015 mm from the centre of a 1.5 mm round test point sat inside the
    pad's bounding square but 0.265 mm clear of its copper, and PCB-VIAPAD
    reported a via inside the pad."""
    via = Via(x_mm=-0.7, y_mm=-0.735, drill_mm=0.2, size_mm=0.45)
    design = _design(_test_point(), (via,))
    assert vias_in_pads(design) == ()
    assert vias_touching_pads(design) == ()


def test_via_ring_reaching_a_round_pad_from_its_corner_box_is_touching():
    # 0.636 mm from the centre of a 1.0 mm circle: outside the copper by
    # 0.136 mm, inside the box, and a 0.2 mm ring reaches the pad.
    via = Via(x_mm=0.45, y_mm=0.45, drill_mm=0.2, size_mm=0.4)
    design = _design(_test_point(1.0), (via,))
    assert vias_in_pads(design) == ()
    assert vias_touching_pads(design) == (("J8", "1"),)


def _roundrect(sx, sy):
    land = Land(
        number="2", x_mm=0.0, y_mm=0.0, size_x_mm=sx, size_y_mm=sy,
        shape="roundrect", roundrect_rratio=0.25,
    )  # fmt: skip
    return {"R11": Part(ref="R11", x_mm=0.0, y_mm=0.0, lands=(land,))}


def test_roundrect_corner_measures_round():
    # dyad.ink main R11:2, a 0.54 x 0.64 mm roundrect (rratio 0.25), via at
    # (-0.403, -0.403): 0.157 mm from the box corner, 0.212 mm from the
    # rounded one pcbnew draws. Clear of a 0.2 mm ring.
    via = Via(x_mm=-0.403, y_mm=-0.403, drill_mm=0.2, size_mm=0.4)
    assert vias_touching_pads(_design(_roundrect(0.54, 0.64), (via,))) == ()


def test_roundrect_straight_edge_is_exact():
    # dyad.ink main C4:2: 0.195 mm off a straight edge laps a 0.2 mm ring
    # by 5 um. pcbnew's exact shape agrees; its polygon cuts the corner.
    via = Via(x_mm=0.45 + 0.195, y_mm=0.1, drill_mm=0.2, size_mm=0.4)
    assert vias_touching_pads(_design(_roundrect(0.9, 0.95), (via,))) == (("R11", "2"),)


def test_via_without_a_size_is_not_judged():
    via = Via(x_mm=10.5 + 0.1, y_mm=10.0, drill_mm=0.2)
    assert vias_touching_pads(_design(_c1(), (via,))) == ()


@pytest.mark.corpus
def test_vias_in_pads_matches_pcbnew_on_real_l45_board(l45):
    """Cross-checked directly against pcbnew.PAD.GetEffectiveShape().Collide()
    on the real board (not just synthetic fixtures): 24 hits, this exact
    ref/pad breakdown. If this ever drifts, the model's geometry - not
    the incident count history - is what to distrust."""
    design = load_pcb(l45 / "LED Sourcev4.1.kicad_pcb")
    hits = vias_in_pads(design)
    by_ref = {}
    for ref, num in hits:
        by_ref.setdefault(ref, []).append(num)
    assert len(hits) == 24
    assert by_ref == {
        "C36": ["1"],
        "R19": ["1"],
        "U10": ["1", "4"],
        "U11": ["1", "4"],
        "U12": ["1", "4"],
        "U13": ["1", "4"],
        "U2": ["1", "4"],
        "U3": ["4"],
        "U4": ["4"],
        "U5": ["4"],
        "U6": ["1", "4"],
        "U7": ["1", "4", "5"],
        "U8": ["1", "4"],
        "U9": ["1", "4"],
    }


# KiCad stores a footprint's pad offsets in a Y-down frame, so a placement
# angle of +90 turns the offsets clockwise on screen. Rotating them the
# other way puts every pad of a rotated footprint in the wrong place. These
# cases are measured: the expected values come from pcbnew's own
# pad.GetPosition() on two real boards.


def test_absolute_pad_center_90_matches_pcbnew():
    # C3, a 0402 at (132.375, 130.705) rotated 90.
    part = Part(ref="C3", x_mm=132.375, y_mm=130.705, rotation_deg=90.0)
    x, y = absolute_pad_center(part, _land(-0.48, 0.0, 0.56, 0.62))
    assert round(x, 4) == 132.375
    assert round(y, 4) == 131.185


def test_absolute_pad_center_minus_90_matches_pcbnew():
    # J4, a JST SH socket at (158.4978, 102.6154) rotated -90.
    # Its two mounting-peg pads sit at local (-+4.8, 1.875), and pcbnew
    # puts them at (156.6228, 97.8154) and (156.6228, 107.4154). Getting
    # the sign wrong mirrored the first one 3.75mm across the footprint
    # origin to (160.3728, 107.4154), landing it on a 3.3OUT via at
    # (159.675, 107.6) - a phantom via-in-pad on a board that has none.
    part = Part(ref="J4", x_mm=158.4978, y_mm=102.6154, rotation_deg=-90.0)
    x, y = absolute_pad_center(part, _land(-4.8, 1.875, 1.2, 1.8))
    assert round(x, 4) == 156.6228
    assert round(y, 4) == 97.8154

    x, y = absolute_pad_center(part, _land(4.8, 1.875, 1.2, 1.8))
    assert round(x, 4) == 156.6228
    assert round(y, 4) == 107.4154


# --- corpus cross-validation ---------------------------------------------

# Cross-validated directly against pcbnew's own pad.GetPosition() on four
# real boards - every SMD pad on L45, T45 v6, T45 v5 and the ICARUS coupon
# (513 + 323 + 171 + 2,939 = 3,946 pads), covering every rotation present
# in the corpus (0/90/180/270). Max discrepancy: 0.0mm. This is a curated,
# deterministic subset of that sweep - one of the farthest-offset pads per
# board per rotation - same pattern as test_zones.py's _L45_SAMPLES. It
# exists because the two cases above are the only failure this bug
# happened to be caught by (a via sitting under the mirrored pad); this
# sweep checks placement geometry directly, on boards with no via to get
# lucky with.
_PCBNEW_CORPUS_SAMPLES = (
    # (fixture, relative_pcb_path, ref, pad, expected_x_mm, expected_y_mm)
    ("l45", "LED Sourcev4.1.kicad_pcb", "U1", "1", 57.2300, 82.9400),
    ("l45", "LED Sourcev4.1.kicad_pcb", "D133", "1", 59.7950, 97.0150),
    ("l45", "LED Sourcev4.1.kicad_pcb", "D134", "3", 58.7875, 105.3400),
    ("t45", "EnlargerTimerv6.0.kicad_pcb", "U5", "1", 146.8500, 49.2850),
    ("t45", "EnlargerTimerv6.0.kicad_pcb", "U1", "15", 67.0100, 54.4350),
    ("t45", "EnlargerTimerv6.0.kicad_pcb", "U6", "4", 108.0125, 82.0000),
    ("t45", "EnlargerTimerv6.0.kicad_pcb", "R26", "1", 106.8220, 89.7629),
)

_PCBNEW_T45V5_SAMPLES = (
    ("U1", "15", 104.2150, 76.4400),
    ("U3", "1", 82.0000, 79.0750),
    ("C6", "1", 124.9900, 92.2400),
    ("C12", "1", 99.1500, 64.8800),
)

_PCBNEW_ICARUS_SAMPLES = (
    ("D3133", "2", 137.4000, 167.1000),
    ("U1", "1", 135.0800, 128.7000),
)


def _pad_center(design, ref, pad):
    part = design.parts[ref]
    land = next(land for land in part.lands if land.number == pad)
    return absolute_pad_center(part, land)


@pytest.mark.corpus
@pytest.mark.parametrize(
    "fixture_name, rel_path, ref, pad, expected_x, expected_y",
    _PCBNEW_CORPUS_SAMPLES,
)
def test_absolute_pad_center_matches_pcbnew_on_corpus(
    request, fixture_name, rel_path, ref, pad, expected_x, expected_y
):
    board_dir = request.getfixturevalue(fixture_name)
    design = load_pcb(board_dir / rel_path)
    x, y = _pad_center(design, ref, pad)
    assert round(x, 4) == expected_x
    assert round(y, 4) == expected_y


@pytest.mark.corpus
@pytest.mark.parametrize("ref, pad, expected_x, expected_y", _PCBNEW_T45V5_SAMPLES)
def test_absolute_pad_center_matches_pcbnew_on_t45_v5(
    t45_v5, ref, pad, expected_x, expected_y
):
    design = load_pcb(t45_v5)
    x, y = _pad_center(design, ref, pad)
    assert round(x, 4) == expected_x
    assert round(y, 4) == expected_y


@pytest.mark.icarus_corpus
@pytest.mark.parametrize("ref, pad, expected_x, expected_y", _PCBNEW_ICARUS_SAMPLES)
def test_absolute_pad_center_matches_pcbnew_on_icarus_coupon(
    icarus, ref, pad, expected_x, expected_y
):
    design = load_pcb(icarus / "coupon-mono" / "coupon.kicad_pcb")
    x, y = _pad_center(design, ref, pad)
    assert round(x, 4) == expected_x
    assert round(y, 4) == expected_y


def test_a_pad_s_box_follows_its_own_stored_angle():
    """A board file stores each pad's angle with its part's already in it.
    Sizing the box by the part's angle alone swapped width and height on
    every pad that also turns within its footprint: an FFC connector's
    mounting tab on a part at -90 on B.Cu came out 1.1 wide instead of 1.8,
    and PCB-VIAPAD put a via 0.20 mm from it that pcbnew puts 0.325 mm
    clear. Checked against pcbnew on 2129 pads of three boards."""
    from kforge.model import Land
    from kforge.model.vias import box_half_extents

    tab = Land("", 0, 0, 1.8, 1.1, "rect", "smd", rotation_deg=180.0)
    assert box_half_extents(tab) == (0.9, 0.55)
    turned = Land("1", 0, 0, 1.0, 0.5, "rect", "smd", rotation_deg=90.0)
    assert box_half_extents(turned) == (0.25, 0.5)


def test_a_via_clear_of_a_turned_tab_is_not_reported():
    from kforge.model import Design, Land, Part, Via
    from kforge.model.vias import vias_touching_pads

    tab = Land("", 0, 0, 1.8, 1.1, "rect", "smd", rotation_deg=180.0)
    part = Part(
        ref="J10", x_mm=10.0, y_mm=10.0, rotation_deg=-90.0, side="B", lands=(tab,)
    )
    # 0.325 mm past the tab's true end along y, a 0.45 mm via: clear.
    via = Via(10.0, 10.0 + 0.55 + 0.325 + 0.0, 0.2, size_mm=0.45)
    design = Design(
        source=Path("b.kicad_pcb"), kind="pcb", parts={"J10": part}, vias=(via,)
    )
    assert vias_in_pads(design) == ()
    assert vias_touching_pads(design) == ()


# --- pads at an oblique angle


def test_a_pad_at_45_degrees_is_boxed_as_it_lies():
    """Only 90 and 270 swapped the sides; any other angle kept the unrotated
    box. A 3 x 0.5 mm pad at 45 degrees reaches 1.24 mm each way, not 1.5
    one way and 0.25 the other."""
    from kforge.model.vias import box_half_extents

    hw, hh = box_half_extents(_land(0, 0, 3.0, 0.5, rotation=45.0))
    assert hw == pytest.approx(1.2374, abs=1e-3)
    assert hh == pytest.approx(1.2374, abs=1e-3)


@pytest.mark.parametrize(
    ("angle", "expected"),
    [(0, (1.5, 0.25)), (90, (0.25, 1.5)), (180, (1.5, 0.25)), (270, (0.25, 1.5))],
)
def test_the_four_square_angles_are_still_exact(angle, expected):
    from kforge.model.vias import box_half_extents

    assert box_half_extents(_land(0, 0, 3.0, 0.5, rotation=angle)) == pytest.approx(
        expected
    )


def _slanted(vias):
    # The pad's long side runs up and to the right on the board: a stored
    # angle of 45 turns the pad that way in KiCad's y-down frame.
    part = Part(
        ref="U1", x_mm=10.0, y_mm=10.0, lands=(_land(0, 0, 3.0, 0.5, rotation=45.0),)
    )
    return _design({"U1": part}, vias)


def test_a_via_on_a_slanted_pad_is_found():
    """0.9 mm along the pad's length from its centre: on the copper. The
    unrotated box, 0.25 mm tall, put it outside and passed it."""
    along = 0.9 * 0.7071
    design = _slanted((Via(x_mm=10.0 + along, y_mm=10.0 - along, drill_mm=0.3),))
    assert vias_in_pads(design) == (("U1", "1"),)


def test_a_via_beside_a_slanted_pad_is_not_in_it():
    """The same distance across the pad instead of along it: 0.9 mm off a
    0.5 mm wide pad, clear of the copper."""
    across = 0.9 * 0.7071
    design = _slanted((Via(x_mm=10.0 + across, y_mm=10.0 + across, drill_mm=0.3),))
    assert vias_in_pads(design) == ()


def test_a_ring_reaching_a_slanted_pad_is_found():
    """Centre 0.45 mm off the pad's long edge, ring 0.6 mm across: the ring
    overlaps the copper."""
    off = (0.25 + 0.2) * 0.7071
    via = Via(x_mm=10.0 + off, y_mm=10.0 + off, drill_mm=0.3, size_mm=0.6)
    assert vias_touching_pads(_slanted((via,))) == (("U1", "1"),)


# --- the mask web between a tented via's drill rim and a mask opening


def _web_design(lands=(), vias=(), part_margin=None, **kw):
    from kforge.model import Design, Part

    part = Part(
        ref="U1", x_mm=0.0, y_mm=0.0, lands=tuple(lands), mask_margin_mm=part_margin
    )
    return Design(
        source=Path("b"), kind="pcb", parts={"U1": part}, vias=tuple(vias), **kw
    )


def _mask_land(margin=None, shape="rect", layers=("F.Cu", "F.Mask"), rratio=0.0):
    # 1 x 1 mm at the origin: its right edge at x = 0.5.
    return Land(
        "1", 0.0, 0.0, 1.0, 1.0, shape, "smd", layers=layers,
        roundrect_rratio=rratio, mask_margin_mm=margin,
    )  # fmt: skip


def _web(design, face="F", at=None):
    from kforge.model.vias import mask_webs

    webs = [w for w in mask_webs(design) if w.face == face]
    if at is not None:
        webs = [w for w in webs if (w.via.x_mm, w.via.y_mm) == at]
    assert len(webs) == 1
    return webs[0]


_CLEAR_VIA = Via(x_mm=1.0, y_mm=0.0, drill_mm=0.2, size_mm=0.3)


def test_mask_web_is_from_the_drill_rim_to_the_pad_opening():
    w = _web(_web_design([_mask_land()], [_CLEAR_VIA]))
    assert w.margin_mm == pytest.approx(0.5 - 0.1)
    assert w.opening == "pad U1:1"


def test_mask_expansion_takes_pad_then_footprint_then_board():
    board = {"mask_expansion_mm": 0.05}
    assert _web(_web_design([_mask_land()], [_CLEAR_VIA], **board)).margin_mm == (
        pytest.approx(0.35)
    )
    footprint = _web_design([_mask_land()], [_CLEAR_VIA], part_margin=0.1, **board)
    assert _web(footprint).margin_mm == pytest.approx(0.3)
    pad = _web_design([_mask_land(0.2)], [_CLEAR_VIA], part_margin=0.1, **board)
    assert _web(pad).margin_mm == pytest.approx(0.2)


def test_a_negative_mask_margin_never_turns_the_opening_inside_out():
    # -0.9 would leave a 1 mm pad with a -0.8 mm opening; KiCad stops at
    # nothing, a point at the pad's centre.
    w = _web(_web_design([_mask_land(-0.9)], [_CLEAR_VIA]))
    assert w.margin_mm == pytest.approx(1.0 - 0.1)


def test_a_grown_rect_opening_rounds_its_corners_by_the_growth():
    # KiCad 10 plots a rect pad grown by 0.1 as a RoundRect aperture of
    # radius 0.1 around the copper's box (checked in a kicad-cli Gerber),
    # so the corner is 0.1 from the copper's corner in every direction.
    via = Via(x_mm=0.7, y_mm=0.7, drill_mm=0.2, size_mm=0.2)
    w = _web(_web_design([_mask_land(0.1)], [via]))
    assert w.margin_mm == pytest.approx(math.hypot(0.2, 0.2) - 0.1 - 0.1)


def test_a_shrunk_rect_opening_keeps_square_corners():
    # Grown by -0.1, the same Gerber has a plain 0.8 x 0.8 rectangle.
    via = Via(x_mm=0.7, y_mm=0.7, drill_mm=0.2, size_mm=0.2)
    w = _web(_web_design([_mask_land(-0.1)], [via]))
    assert w.margin_mm == pytest.approx(math.hypot(0.3, 0.3) - 0.1)


def test_a_grown_roundrect_opening_grows_its_corner_radius():
    # A 1 x 1 roundrect at rratio 0.25 rounds by 0.25; grown by 0.1, by 0.35
    # (the Gerber's RoundRect radius).
    via = Via(x_mm=0.8, y_mm=0.8, drill_mm=0.2, size_mm=0.2)
    w = _web(_web_design([_mask_land(0.1, "roundrect", rratio=0.25)], [via]))
    corner = 0.6 - 0.35
    assert w.margin_mm == pytest.approx(
        math.hypot(0.8 - corner, 0.8 - corner) - 0.35 - 0.1
    )


def test_a_pad_that_opens_no_mask_on_a_face_is_no_opening_there():
    d = _web_design([_mask_land()], [_CLEAR_VIA])
    assert _web(d, "B").margin_mm is None
    both = _web_design([_mask_land(layers=("*.Cu", "*.Mask"))], [_CLEAR_VIA])
    assert _web(both, "B").margin_mm == pytest.approx(0.4)


def test_the_pad_a_via_sits_in_is_left_to_the_via_in_pad_check():
    inside = Via(x_mm=0.0, y_mm=0.0, drill_mm=0.2, size_mm=0.3)
    w = _web(_web_design([_mask_land()], [inside]))
    assert w.margin_mm is None


def test_a_via_untented_on_a_face_is_not_measured_there():
    open_front = Via(1.0, 0.0, 0.2, size_mm=0.3, tented_front=False)
    from kforge.model.vias import mask_webs

    webs = mask_webs(_web_design([_mask_land()], [open_front]))
    assert [w.face for w in webs] == ["B"]


def test_the_board_s_tenting_holds_unless_the_via_says():
    from kforge.model.vias import mask_webs

    plain = Via(1.0, 0.0, 0.2, size_mm=0.3)
    own = Via(5.0, 0.0, 0.2, size_mm=0.3, tented_front=True)
    webs = mask_webs(_web_design([], [plain, own], tent_front=False))
    assert sorted((w.via.x_mm, w.face) for w in webs) == [
        (1.0, "B"),
        (5.0, "B"),
        (5.0, "F"),
    ]


def test_an_untented_via_is_an_opening_for_its_neighbour():
    neighbour = Via(1.6, 0.0, 0.2, size_mm=0.3, tented_front=False)
    w = _web(
        _web_design([], [_CLEAR_VIA, neighbour], mask_expansion_mm=0.05), at=(1.0, 0.0)
    )
    # 0.6 between centres, less the neighbour's 0.15 + 0.05 opening and
    # this via's 0.1 drill radius.
    assert w.margin_mm == pytest.approx(0.3)
    assert w.opening == "the untented via at (1.6, 0)"


def test_a_blind_via_is_not_measured_on_a_face_it_does_not_reach():
    from kforge.model.vias import mask_webs

    blind = Via(1.0, 0.0, 0.1, kind="blind", bottom_layer="In1.Cu", size_mm=0.25)
    assert [w.face for w in mask_webs(_web_design([], [blind]))] == ["F"]


def test_a_filled_mask_shape_over_the_hole_is_a_negative_web():
    from kforge.model import Graphic

    square = ((0.0, -1.0), (2.0, -1.0), (2.0, 1.0), (0.0, 1.0), (0.0, -1.0))
    art = Graphic("F.Mask", "poly", True, points=square)
    w = _web(_web_design([], [_CLEAR_VIA], graphics=(art,)))
    assert w.margin_mm == pytest.approx(-0.1)
    outline = Graphic("F.Mask", "poly", False, points=square, width_mm=0.1)
    w = _web(_web_design([], [_CLEAR_VIA], graphics=(outline,)))
    # Unfilled: only its 0.1 mm stroke opens, 1 mm away along x and y.
    assert w.margin_mm == pytest.approx(1.0 - 0.05 - 0.1)
    assert w.opening == "mask graphic on F.Mask"


def test_a_zone_filled_on_a_mask_layer_is_an_opening():
    from kforge.model import FilledZone

    ring = ((1.5, -1.0), (3.0, -1.0), (3.0, 1.0), (1.5, 1.0))
    zone = FilledZone(None, "F.Mask", ring, 1.5, -1.0, 3.0, 1.0)
    w = _web(_web_design([], [_CLEAR_VIA], zones=(zone,)))
    assert w.margin_mm == pytest.approx(0.4)
    assert w.opening == "mask zone on F.Mask"


def test_a_ring_that_exactly_meets_a_pad_edge_counts_despite_float_error():
    """ICARUS rev-a2 display: a 0.35 mm via at (34.075, 26.625) sits exactly
    0.175 mm from U5 pad 7's edge, but the float gap came out as
    0.17500000000000426 and the ring was not reported. A ring that only
    meets the pad edge counts."""
    pad = Land("7", -3.475, 0.4, 0.75, 0.2, "rect", "smd", layers=("B.Cu", "B.Mask"))
    part = Part(
        ref="U5", x_mm=37.0, y_mm=26.15, rotation_deg=0.0, side="B", lands=(pad,)
    )
    via = Via(x_mm=34.075, y_mm=26.625, drill_mm=0.15, size_mm=0.35)
    design = _design({"U5": part}, (via,))
    assert vias_touching_pads(design) == (("U5", "7"),)


def test_a_ring_exactly_on_a_pad_edge_is_left_out_of_the_mask_web():
    from kforge.model.vias import mask_webs

    pad = Land("7", -3.475, 0.4, 0.75, 0.2, "rect", "smd", layers=("B.Cu", "B.Mask"))
    part = Part(
        ref="U5", x_mm=37.0, y_mm=26.15, rotation_deg=0.0, side="B", lands=(pad,)
    )
    via = Via(x_mm=34.075, y_mm=26.625, drill_mm=0.15, size_mm=0.35)
    webs = mask_webs(_design({"U5": part}, (via,)))
    assert [w.margin_mm for w in webs if w.face == "B"] == [None]


def _u5_exposed():
    """ICARUS rev-a2 display's U5: exposed pad 61 on B.Cu, its paste split
    into four unnamed B.Paste-only windows, and one mask-only aperture
    added here beside it."""
    pad = Land("61", 0.0, 0.0, 3.0, 3.0, "rect", "smd", layers=("B.Cu", "B.Mask"))
    paste = tuple(
        Land("", x, y, 1.15, 1.15, "rect", "smd", layers=("B.Paste",))
        for x in (-0.75, 0.75)
        for y in (-0.75, 0.75)
    )
    window = Land("", 3.0, 0.0, 0.4, 0.4, "rect", "smd", layers=("B.Mask",))
    return Part(ref="U5", x_mm=37.0, y_mm=26.15, side="B", lands=(pad, *paste, window))


def test_a_paste_only_window_is_not_a_pad_a_via_sits_in_or_reaches():
    """The via at (37, 25.35) sits in pad 61; its ring also reached two of
    the paste windows, a ring:U5: finding for an aperture with no copper."""
    via = Via(x_mm=37.0, y_mm=25.35, drill_mm=0.15, size_mm=0.35)
    design = _design({"U5": _u5_exposed()}, (via,))
    assert vias_in_pads(design) == (("U5", "61"),)
    assert vias_touching_pads(design) == ()


def test_a_mask_only_aperture_is_no_pad_but_is_a_mask_opening():
    from kforge.model.vias import mask_webs

    # 0.3 mm right of the window's edge (x = 40.2): clear of any copper.
    via = Via(x_mm=40.5, y_mm=26.15, drill_mm=0.2, size_mm=0.3)
    design = _design({"U5": _u5_exposed()}, (via,))
    assert vias_in_pads(design) == ()
    assert vias_touching_pads(design) == ()
    (web,) = [w for w in mask_webs(design) if w.face == "B"]
    assert web.margin_mm == pytest.approx(0.3 - 0.1)
    assert web.opening == "pad U5:"


def test_a_via_inside_a_mask_only_aperture_is_measured_against_it():
    from kforge.model.vias import mask_webs

    via = Via(x_mm=40.0, y_mm=26.15, drill_mm=0.2, size_mm=0.3)
    design = _design({"U5": _u5_exposed()}, (via,))
    assert vias_in_pads(design) == ()
    (web,) = [w for w in mask_webs(design) if w.face == "B"]
    assert web.margin_mm == pytest.approx(-0.1)


# --- custom pads: copper drawn round an anchor


def _custom_design(vias, rotation=0.0, mask=True):
    """dyad.ink's USB-C shell tab, squared off: a 5 um anchor at (20, 20),
    and 0.9 x 1.4 mm of copper drawn from 0.6 left to 0.3 right of it, 0.7
    either way in y."""
    from kforge.model import PadDrawing

    ring = ((-0.6, -0.7), (0.3, -0.7), (0.3, 0.7), (-0.6, 0.7), (-0.6, -0.7))
    land = replace(
        _land(0.0, 0.0, 0.005, 0.005, rotation=rotation),
        shape="custom",
        pad_type="smd",
        layers=("F.Cu", "F.Mask") if mask else ("F.Cu",),
        drawn=(PadDrawing(ring, 0.0, True),),
    )
    part = Part(ref="J1", x_mm=20, y_mm=20, rotation_deg=rotation, lands=(land,))
    return _design({"J1": part}, tuple(vias))


def _small_via(x, y):
    return Via(x_mm=x, y_mm=y, drill_mm=0.2, size_mm=0.4)


def test_a_via_in_a_custom_pad_s_drawn_copper_is_in_the_pad():
    assert vias_in_pads(_custom_design([_small_via(19.6, 20.5)])) == (("J1", "1"),)
    assert vias_in_pads(_custom_design([_small_via(20.5, 20.5)])) == ()
    # Turned 90 degrees the tab reaches 0.6 mm down the board, not left.
    turned = _custom_design([_small_via(20.5, 20.4)], rotation=90.0)
    assert vias_in_pads(turned) == (("J1", "1"),)
    assert vias_in_pads(_custom_design([_small_via(20.0, 19.6)], rotation=90.0)) == ()


def test_a_ring_reaching_a_custom_pad_s_drawn_copper_touches_it():
    assert vias_touching_pads(_custom_design([_small_via(20.45, 20)])) == (("J1", "1"),)
    assert vias_touching_pads(_custom_design([_small_via(20.55, 20)])) == ()


def test_a_custom_pad_opens_the_mask_over_all_it_draws():
    from kforge.model.vias import mask_webs

    via = replace(_small_via(20.6, 20), tented_front=True, tented_back=True)
    front = next(w for w in mask_webs(_custom_design([via])) if w.face == "F")
    # 0.6 from the anchor, less 0.3 of copper and the drill's 0.1.
    assert front.margin_mm == pytest.approx(0.2)
    bare = _custom_design([via], mask=False)
    assert next(w for w in mask_webs(bare) if w.face == "F").margin_mm is None


def test_a_custom_pad_s_box_holds_all_it_draws():
    from kforge.model.vias import box_half_extents

    (land,) = _custom_design([]).parts["J1"].lands
    # The box is centred on the pad's place, so it takes the longer reach.
    assert box_half_extents(land) == pytest.approx((0.6, 0.7))
    (turned,) = _custom_design([], rotation=90.0).parts["J1"].lands
    assert box_half_extents(turned) == pytest.approx((0.7, 0.6))
