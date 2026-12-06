from pathlib import Path

import pytest

from kforge.model import Design, FilledZone
from kforge.model.from_pcb import load_pcb
from kforge.model.zones import on_copper


def _square(cx, cy, half, layer="F.Cu", net="GND"):
    pts = (
        (cx - half, cy - half),
        (cx + half, cy - half),
        (cx + half, cy + half),
        (cx - half, cy + half),
    )
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return FilledZone(net, layer, pts, min(xs), min(ys), max(xs), max(ys))


def _design(zones):
    return Design(source=Path("x"), kind="pcb", zones=zones)


def test_point_inside_square_zone():
    assert on_copper(_design((_square(10, 10, 5),)), "F.Cu", 10, 10) is True


def test_point_outside_square_zone():
    assert on_copper(_design((_square(10, 10, 5),)), "F.Cu", 30, 30) is False


def test_point_on_different_layer_is_not_on_copper():
    d = _design((_square(10, 10, 5, layer="F.Cu"),))
    assert on_copper(d, "B.Cu", 10, 10) is False


def test_no_zones_is_never_on_copper():
    assert on_copper(_design(()), "F.Cu", 10, 10) is False


def test_net_filter_excludes_other_nets_copper():
    # Caught the hard way: an unfiltered "any copper" query counted a GND
    # pour as if it were part of a nearby +12V connector's current path,
    # inflating a real ampacity measurement ~4x on the L45 corpus board.
    d = _design((_square(10, 10, 5, net="GND"),))
    assert on_copper(d, "F.Cu", 10, 10) is True  # any net: present
    assert on_copper(d, "F.Cu", 10, 10, net="GND") is True  # matching net
    assert on_copper(d, "F.Cu", 10, 10, net="+12V") is False  # different net


def test_net_filter_none_matches_any_net():
    d = _design((_square(10, 10, 5, net="GND"), _square(30, 30, 5, net="+12V")))
    assert on_copper(d, "F.Cu", 30, 30) is True
    assert on_copper(d, "F.Cu", 30, 30, net="GND") is False


def test_multiple_islands_same_layer():
    d = _design((_square(10, 10, 2), _square(50, 50, 2)))
    assert on_copper(d, "F.Cu", 50, 50) is True
    assert on_copper(d, "F.Cu", 30, 30) is False


def test_fracture_slit_hole_is_excluded():
    # A ring shaped like KiCad's own fracture output: an outer square with
    # an inner square hole, spliced by a zero-width slit rather than a
    # separate contour. KiCad always saves a fill this way, so it is the
    # only shape kforge ever needs to read.
    # Outer 0..20, hole 8..12, slit along y=10 at x=12..20.
    points = (
        (0, 0),
        (20, 0),
        (20, 10),
        (12, 10),  # slit out to the hole
        (12, 8),
        (8, 8),
        (8, 12),
        (12, 12),
        (12, 10),  # around the hole
        (20, 10),
        (20, 20),
        (0, 20),  # slit back, rest of outer ring
    )
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    z = FilledZone("GND", "F.Cu", points, min(xs), min(ys), max(xs), max(ys))
    d = _design((z,))
    assert on_copper(d, "F.Cu", 2, 2) is True  # solid copper
    assert on_copper(d, "F.Cu", 10, 10) is False  # inside the hole
    assert on_copper(d, "F.Cu", 18, 18) is True  # solid copper, far corner


# --- parsing -----------------------------------------------------------

_ONE_ZONE = (
    '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
    '  (zone (net "GND") (layer "F.Cu")\n'
    "    (polygon (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))\n"
    '    (filled_polygon (layer "F.Cu")\n'
    "      (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))))\n"
)


def test_zone_parsed_with_net_and_layer(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(_ONE_ZONE)
    zones = load_pcb(p).zones
    assert len(zones) == 1
    z = zones[0]
    assert z.net == "GND" and z.layer == "F.Cu"
    assert (z.min_x_mm, z.min_y_mm, z.max_x_mm, z.max_y_mm) == (0, 0, 10, 10)


def test_zone_without_net_is_keepout(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (zone (layer "F.Cu")\n'
        "    (polygon (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))\n"
        '    (filled_polygon (layer "F.Cu")\n'
        "      (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))))\n"
    )
    zones = load_pcb(p).zones
    assert len(zones) == 1 and zones[0].net is None


def test_zone_with_no_fill_contributes_nothing(tmp_path):
    # Legitimately unfilled - a keepout, or a zone nobody has filled yet.
    # Not an error; just no FilledZone entries.
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (zone (net "GND") (layer "F.Cu")\n'
        "    (polygon (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))))\n"
    )
    assert load_pcb(p).zones == ()


def test_multi_layer_zone_yields_one_filledzone_per_layer(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (zone (net "GND") (layers "F.Cu" "B.Cu")\n'
        "    (polygon (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))\n"
        '    (filled_polygon (layer "F.Cu")\n'
        "      (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))\n"
        '    (filled_polygon (layer "B.Cu")\n'
        "      (pts (xy 0 0) (xy 5 0) (xy 5 5) (xy 0 5)))))\n"
    )
    zones = load_pcb(p).zones
    assert {z.layer for z in zones} == {"F.Cu", "B.Cu"}


def test_multiple_filled_polygon_islands_same_layer(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (zone (net "GND") (layer "F.Cu")\n'
        "    (polygon (pts (xy 0 0) (xy 100 0) (xy 100 100) (xy 0 100)))\n"
        '    (filled_polygon (layer "F.Cu")\n'
        "      (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))\n"
        '    (filled_polygon (layer "F.Cu")\n'
        "      (pts (xy 50 50) (xy 60 50) (xy 60 60) (xy 50 60)))))\n"
    )
    zones = load_pcb(p).zones
    assert len(zones) == 2
    assert all(z.layer == "F.Cu" for z in zones)


# --- declared outlines, separate from what was actually poured ----------
# ICARUS field report 03: kforge only ever modelled FILLED polygons, so a
# board whose zones were never poured looked to every caller like a board
# with no zones at all - the one case the staleness gate most needs to see.


def test_outline_records_a_zone_that_was_never_poured(tmp_path):
    """The real shape, taken from the ICARUS coupon at 6617a25: KiCad writes
    `(fill yes ...)` iff the zone HAS fill data, so a zone drawn and never
    poured carries a bare `(fill ...)` and no filled_polygon at all."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (zone (net "/A1_GND") (layer "In1.Cu")\n'
        '    (uuid "353ad319-a6dc-40af-9ad7-b1886942f5e4")\n'
        "    (hatch edge 0.5) (min_thickness 0.1)\n"
        "    (fill (thermal_gap 0.5) (thermal_bridge_width 0.5))\n"
        "    (polygon (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))))\n"
    )
    d = load_pcb(p)
    assert d.zones == ()  # nothing poured
    assert len(d.zone_outlines) == 1
    z = d.zone_outlines[0]
    assert z.net == "/A1_GND" and z.layers == ("In1.Cu",)
    assert z.is_filled is False
    assert z.is_keepout is False
    assert z.filled_layers == frozenset()
    assert z.uuid == "353ad319-a6dc-40af-9ad7-b1886942f5e4"


def test_outline_records_which_layers_carry_fill(tmp_path):
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (zone (net "GND") (layers "F.Cu" "B.Cu") (fill yes)\n'
        "    (polygon (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))\n"
        '    (filled_polygon (layer "F.Cu")\n'
        "      (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))))\n"
    )
    z = load_pcb(p).zone_outlines[0]
    assert z.layers == ("F.Cu", "B.Cu")
    assert z.filled_layers == frozenset({"F.Cu"})
    assert z.is_filled is True


def test_outline_marks_a_rule_area_as_keepout(tmp_path):
    """A rule area is never poured by design. It must not read as an
    unpoured copper zone."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (zone (net "") (layers "F.Cu" "B.Cu")\n'
        "    (keepout (tracks not_allowed) (copperpour not_allowed))\n"
        "    (fill (thermal_gap 0.5))\n"
        "    (polygon (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))))\n"
    )
    z = load_pcb(p).zone_outlines[0]
    assert z.is_keepout is True
    assert z.is_filled is False


def test_zone_net_prefers_the_name_over_the_ordinal(tmp_path):
    """KiCad 9 and earlier put the net NUMBER in (net ...) and the name in a
    separate (net_name ...). Numbers are reassigned on every netlist import,
    so a finding keyed on one silently stops matching - or starts matching a
    different net - and "zone 2 was never poured" tells the reader nothing."""
    p = tmp_path / "b.kicad_pcb"
    p.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (zone (net 2) (net_name "/GND") (layer "F.Cu") (fill yes)\n'
        "    (polygon (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))\n"
        '    (filled_polygon (layer "F.Cu")\n'
        "      (pts (xy 0 0) (xy 10 0) (xy 10 10) (xy 0 10)))))\n"
    )
    d = load_pcb(p)
    assert d.zone_outlines[0].net == "/GND"
    assert d.zones[0].net == "/GND"


# --- corpus cross-validation --------------------------------------------

# Cross-validated directly against pcbnew.ZONE.GetFilledPolysList(layer)
# .Contains() on the real L45 board (not just synthetic fixtures) - a
# 2,376-point off-grid sweep across all 4 copper layers matched kforge's
# on_copper() exactly (0 mismatches; a 1mm-grid sweep first turned up 9
# mismatches, all points sitting at exactly 0.0mm from a polygon edge -
# genuine point-on-boundary ambiguity, not a bug, avoided here by using an
# irrational-ish step size). This is a curated, deterministic subset of
# that sweep, same pattern as test_vias.py's pcbnew cross-check.
_L45_SAMPLES = (
    ("F.Cu", 73.25, 83.05, True),
    ("F.Cu", 51.37, 114.91, True),
    ("F.Cu", 138.89, 67.12, True),
    ("F.Cu", 127.95, 104.29, True),
    ("F.Cu", 122.48, 88.36, True),
    ("F.Cu", 84.19, 104.29, True),
    ("F.Cu", 78.72, 83.05, False),
    ("F.Cu", 160.77, 157.39, False),
    ("F.Cu", 73.25, 146.77, False),
    ("F.Cu", 171.71, 141.46, False),
    ("F.Cu", 138.89, 83.05, False),
    ("F.Cu", 67.78, 56.5, False),
    ("B.Cu", 51.37, 130.84, True),
    ("B.Cu", 62.31, 98.98, True),
    ("B.Cu", 84.19, 67.12, True),
    ("B.Cu", 84.19, 109.6, True),
    ("B.Cu", 133.42, 56.5, True),
    ("B.Cu", 144.36, 98.98, True),
    ("B.Cu", 56.84, 130.84, False),
    ("B.Cu", 122.48, 157.39, False),
    ("B.Cu", 84.19, 130.84, False),
    ("B.Cu", 155.3, 146.77, False),
    ("B.Cu", 182.65, 152.08, False),
    ("B.Cu", 122.48, 146.77, False),
    ("In1.Cu", 160.77, 98.98, True),
    ("In1.Cu", 106.07, 141.46, True),
    ("In1.Cu", 166.24, 141.46, True),
    ("In1.Cu", 122.48, 120.22, True),
    ("In1.Cu", 51.37, 83.05, True),
    ("In1.Cu", 89.66, 152.08, True),
    ("In1.Cu", 111.54, 141.46, False),
    ("In1.Cu", 89.66, 157.39, False),
    ("In1.Cu", 84.19, 56.5, False),
    ("In1.Cu", 56.84, 104.29, False),
    ("In1.Cu", 62.31, 56.5, False),
    ("In1.Cu", 155.3, 162.7, False),
    ("In2.Cu", 78.72, 93.67, True),
    ("In2.Cu", 73.25, 152.08, True),
    ("In2.Cu", 149.83, 157.39, True),
    ("In2.Cu", 78.72, 61.81, True),
    ("In2.Cu", 144.36, 152.08, True),
    ("In2.Cu", 144.36, 72.43, True),
    ("In2.Cu", 182.65, 162.7, False),
    ("In2.Cu", 89.66, 157.39, False),
    ("In2.Cu", 56.84, 93.67, False),
    ("In2.Cu", 155.3, 157.39, False),
    ("In2.Cu", 166.24, 162.7, False),
    ("In2.Cu", 62.31, 93.67, False),
)


@pytest.mark.corpus
def test_on_copper_matches_pcbnew_on_real_l45_board(l45):
    design = load_pcb(l45 / "LED Sourcev4.1.kicad_pcb")
    for layer, x, y, expected in _L45_SAMPLES:
        assert on_copper(design, layer, x, y) is expected, (layer, x, y)
