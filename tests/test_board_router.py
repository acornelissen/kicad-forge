"""kforge.board.router: what board route adds to KiCad's Specctra export,
read from the board by kforge, with no KiCad. Each was proven equal to what
pcbnew gave on the example and on dyad.ink's and MRBP's boards before the
pcbnew version was retired."""

from pathlib import Path
from typing import Any

from kforge.board.router import (
    inset,
    keep_clear_pads,
    own_clearance_pins,
    pour_outlines,
)
from kforge.model import Design, Land, Part, Stackup, ZoneOutline


def _design(parts=(), zones=(), layers=("F.Cu", "B.Cu"), names=None) -> Design:
    d = Design(source=Path("b.kicad_pcb"), kind="pcb")
    d.stackup = Stackup(copper_layers=layers, layer_names=names or {})
    d.parts = {p.ref: p for p in parts}
    d.zone_outlines = tuple(zones)
    return d


def _pad(number="1", **kw) -> Land:
    args: dict[str, Any] = {"x_mm": 0.0, "y_mm": 0.0, "size_x_mm": 1.0, "size_y_mm": 1.0,
            "shape": "circle", "pad_type": "smd", "layers": ("F.Cu", "F.Mask")}  # fmt: skip
    return Land(number=number, **{**args, **kw})


def test_a_plated_hole_with_no_net_is_kept_clear_on_the_boards_layers_only():
    """pcbnew named all 32 copper layers KiCad can have for a plated "*.Cu"
    pad, and Freerouting 2.4.1 refuses a keep-out on a layer the board does
    not have: it could not load the input at all ("Cannot read field
    shapeList because area is null"), so any board with a bare plated
    mounting pad that asked for a clearance of its own could not be routed.
    A non-plated hole's copper is on its outer layers only."""
    plated = _pad("1", pad_type="thru_hole", layers=("*.Cu", "*.Mask"),
                  size_x_mm=4.0, size_y_mm=4.0, clearance_mm=0.1)  # fmt: skip
    npth = _pad("", pad_type="np_thru_hole", layers=("*.Cu", "*.Mask"),
                size_x_mm=0.65, size_y_mm=0.65, clearance_mm=0.2)  # fmt: skip
    d = _design(
        [Part(ref="H1", x_mm=10.0, y_mm=20.0, lands=(plated, npth))],
        layers=("F.Cu", "B.Cu", "In1.Cu", "In2.Cu"),
    )
    hole, bare = keep_clear_pads(d)
    assert hole == {"layers": ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"],
                    "x_um": 10000, "y_um": -20000, "diameter_um": 4200}  # fmt: skip
    assert bare["layers"] == ["F.Cu", "B.Cu"] and bare["diameter_um"] == 1050


def test_a_keep_out_names_a_layer_as_the_board_names_it():
    fid = _pad("", clearance_mm=0.6)
    d = _design([Part(ref="FID1", lands=(fid,))], names={"F.Cu": "Top"})
    assert keep_clear_pads(d)[0]["layers"] == ["Top"]


def test_an_oblique_pad_is_kept_clear_by_its_box_at_that_angle():
    """A 1 x 0.5 mm rectangle at 45 degrees on a part at 30: its box is
    (1 + 0.5) / sqrt 2 square, and the pad turns with its part."""
    pad = _pad("", shape="rect", size_x_mm=1.0, size_y_mm=0.5, x_mm=1.0,
               rotation_deg=45.0, clearance_mm=0.2)  # fmt: skip
    d = _design([Part(ref="X1", x_mm=5.0, y_mm=5.0, rotation_deg=30.0, lands=(pad,))])
    (got,) = keep_clear_pads(d)
    assert got["diameter_um"] == round(1.5 / 2**0.5 * 1000 + 400)
    # Turned by -30 degrees in KiCad's y-down frame: (cos 30, -sin 30).
    assert (got["x_um"], got["y_um"]) == (5866, -4500)


def test_a_netted_pad_asking_for_clearance_is_named_by_part_and_pin():
    lands = (
        _pad("1", net="GND", clearance_mm=0.6),
        _pad("2", net="VCC"),
        _pad("3", net="GND", clearance_mm=0.25),
        _pad("3", net="GND", clearance_mm=0.25),  # a repeated number
        _pad("4", clearance_mm=0.5),  # no net: a keep-out instead
    )
    d = _design([Part(ref="U2", lands=lands), Part(ref="R1", lands=lands[:1])])
    assert own_clearance_pins(d) == [
        {"ref": "R1", "pin": "1", "clearance_um": 600},
        {"ref": "U2", "pin": "1", "clearance_um": 600},
    ]


def _square(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def test_an_inset_rectangle_shrinks_by_the_inset_on_every_side():
    (ring,) = inset([_square(0, 0, 10_000_000, 4_000_000)], 600_000)
    xs, ys = [x for x, _ in ring], [y for _, y in ring]
    assert (min(xs), max(xs), min(ys), max(ys)) == (
        600_000,
        9_400_000,
        600_000,
        3_400_000,
    )


def test_an_inset_starts_where_pcbnew_started_it():
    """After the top edge's left end, as KiCad's polygon engine gave it: the
    same polygon from any start, but the router's input stays byte for
    byte what pcbnew wrote."""
    (ring,) = inset([_square(0, 0, 10_000_000, 4_000_000)], 600_000)
    assert ring[0] == (9_400_000, 600_000) and ring[-1] == (600_000, 600_000)


def test_an_inset_chamfers_an_inner_corner():
    """An L's inner corner is cut at the inset's distance from it, as
    pcbnew's CHAMFER_ALL_CORNERS cuts it: two points, not one."""
    ell = [(0, 0), (4_000_000, 0), (4_000_000, 2_000_000), (2_000_000, 2_000_000),
           (2_000_000, 4_000_000), (0, 4_000_000)]  # fmt: skip
    (ring,) = inset([ell], 600_000)
    assert len(ring) == 7
    assert (2_600_000, 2_600_000) not in ring


def test_a_pour_with_a_neck_comes_apart_into_each_piece():
    dumbbell = [(2, 2), (6, 2), (6, 3.5), (10, 3.5), (10, 2), (14, 2), (14, 6),
                (10, 6), (10, 4.5), (6, 4.5), (6, 6), (2, 6)]  # fmt: skip
    ring = tuple((x, y) for x, y in dumbbell)
    zone = ZoneOutline(net="+5V", layers=("F.Cu",), is_filled=True,
                       is_keepout=False, filled_layers=frozenset(), uuid="z",
                       name="kforge:pour:+5V", outline=(ring,))  # fmt: skip
    plane = ZoneOutline(net="GND", layers=("B.Cu",), is_filled=True,
                        is_keepout=False, filled_layers=frozenset(), uuid="p",
                        name="kforge:plane:GND", outline=(ring,))  # fmt: skip
    pieces = pour_outlines(_design(zones=[zone, plane]))
    assert len(pieces) == 2 and all(p["layers"] == ["F.Cu"] for p in pieces)
    # In the router's frame: micrometres, y up.
    assert pieces[0]["points_um"][0] == [13400, -2600]
