"""kforge board place: pack each passive next to the pins it serves.

The packer works on a geometry dump (kforge.board.place.Layout) that pcbnew
writes for a real board; these tests build one by hand. Frame: the outline
drawing's, mm, y up, as kforge board sync's placements use.
"""

from __future__ import annotations

import math

import pytest

from kforge import ForgeError


def _two_pad(net1, net2, half=0.5, pad=0.3):
    """A 0402-ish part: pads at -half and +half along x at 0 degrees, a
    courtyard round both. Offsets at each quarter turn, as pcbnew reports
    them once sync has turned the part."""
    shapes = {}
    for rot in (0, 90, 180, 270):
        t = math.radians(rot)
        p1 = (-half * math.cos(t), -half * math.sin(t))
        bx, by = (half + pad, pad) if rot in (0, 180) else (pad, half + pad)
        shapes[str(rot)] = {
            "pads": {"1": [round(p1[0], 6), round(p1[1], 6)],
                     "2": [round(-p1[0], 6), round(-p1[1], 6)]},
            "box": [-bx, -by, bx, by],
        }  # fmt: skip
    return {
        "side": "F", "pos": [50.0, 50.0], "rot": 0.0,
        "pads": [{"num": "1", "net": net1, "pos": [50.0, 50.0], "box": [0, 0, 0, 0], "sides": ["F"]},
                 {"num": "2", "net": net2, "pos": [50.0, 50.0], "box": [0, 0, 0, 0], "sides": ["F"]}],
        "box": None,
        "shapes": {"F": shapes, "B": shapes},
    }  # fmt: skip


def _ic(x, y, pins):
    """A fixed part at (x, y): a 2 x 2 mm courtyard, one pad per (num, net,
    dx, dy)."""
    return {
        "side": "F", "pos": [x, y], "rot": 0.0,
        "pads": [{"num": n, "net": net, "pos": [x + dx, y + dy],
                  "box": [x + dx - 0.15, y + dy - 0.15, x + dx + 0.15, y + dy + 0.15],
                  "sides": ["F"]} for n, net, dx, dy in pins],
        "box": [x - 1, y - 1, x + 1, y + 1],
        "shapes": {},
    }  # fmt: skip


def _layout(parts, keepouts=(), outline=((0, 0), (20, 0), (20, 20), (0, 20))):
    from kforge.board.place import Layout

    return Layout(
        outline=[list(map(list, outline))],
        holes=[],
        keepouts={"F": [list(map(list, k)) for k in keepouts], "B": []},
        vias=[],
        parts=parts,
    )


def _pads_at(layout, ref, x, y, rot):
    shape = layout.parts[ref]["shapes"]["F"][str(int(rot))]
    return {n: (x + dx, y + dy) for n, (dx, dy) in shape["pads"].items()}


def test_a_decoupling_cap_goes_beside_its_pin():
    from kforge.board.place import pack

    layout = _layout({"U1": _ic(10, 10, [("1", "VDD", 1.2, 0), ("2", "GND", -1.2, 0)]),
                      "C1": _two_pad("VDD", "GND")})  # fmt: skip
    ((x, y, rot, side),) = pack(layout, anchors={"U1"}, side="F").placements.values()
    pads = _pads_at(layout, "C1", x, y, rot)
    assert side == "F"
    assert math.dist(pads["1"], (11.2, 10)) < 1.2  # VDD pad hard against VDD pin


def test_nothing_overlaps_an_anchor_or_another_packed_part():
    from kforge.board.place import pack

    layout = _layout({"U1": _ic(10, 10, [("1", "VDD", 1.2, 0)]),
                      "C1": _two_pad("VDD", "GND"), "C2": _two_pad("VDD", "GND"),
                      "C3": _two_pad("VDD", "GND")})  # fmt: skip
    result = pack(layout, anchors={"U1"}, side="F")
    boxes = [(9, 9, 11, 11)]
    for ref, (x, y, rot, _) in result.placements.items():
        b = layout.parts[ref]["shapes"]["F"][str(int(rot))]["box"]
        boxes.append((x + b[0], y + b[1], x + b[2], y + b[3]))
    for i, a in enumerate(boxes):
        for b in boxes[i + 1 :]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1]


def test_a_part_stays_inside_the_board_and_out_of_keep_outs():
    """A keep-out is a footprint-only rule area: the corridor an FPC lies
    in, or the copper a generated matrix will need."""
    from kforge.board.place import pack

    keep = [(11.5, 8), (14, 8), (14, 12), (11.5, 12)]
    layout = _layout({"U1": _ic(17.5, 10, [("1", "VDD", 1.2, 0)]),
                      "C1": _two_pad("VDD", "GND")}, keepouts=[keep])  # fmt: skip
    ((x, y, rot, _),) = pack(
        layout, anchors={"U1"}, side="F", edge=0.35
    ).placements.values()
    b = layout.parts["C1"]["shapes"]["F"][str(int(rot))]["box"]
    x0, y0, x1, y1 = x + b[0], y + b[1], x + b[2], y + b[3]
    assert x1 <= 20 - 0.35 and y0 >= 0.35
    assert x1 <= 11.5 or x0 >= 14 or y1 <= 8 or y0 >= 12


def test_a_pin_target_beats_the_nearest_pin_on_a_shared_rail():
    """On a rail with many pins, 'nearest pin on the net' puts a cap by
    whichever part is closest. A pin target aims it at the one it serves."""
    from kforge.board.place import pack

    layout = _layout({"U1": _ic(4, 10, [("1", "VBAT", 1.2, 0)]),
                      "U2": _ic(16, 10, [("5", "VBAT", -1.2, 0)]),
                      "C1": _two_pad("VBAT", "GND")})  # fmt: skip
    (x, _y, _, _), = pack(layout, anchors={"U1", "U2"}, side="F",
                         pins={"C1": ("U2", "5")}).placements.values()  # fmt: skip
    assert x > 10


def test_a_chain_is_packed_link_by_link():
    """An RF match runs pin -> L -> C: the C is packed against the L once
    the L is down, not left for wherever there is room."""
    from kforge.board.place import pack

    layout = _layout({"U1": _ic(10, 10, [("1", "ANT", 1.2, 0)]),
                      "L1": _two_pad("ANT", "RF_M"), "C1": _two_pad("RF_M", "GND")})  # fmt: skip
    p = pack(layout, anchors={"U1"}, side="F").placements
    l_pads = _pads_at(layout, "L1", *p["L1"][:3])
    c_pads = _pads_at(layout, "C1", *p["C1"][:3])
    assert math.dist(l_pads["2"], c_pads["1"]) < 1.5


def test_an_unplaced_part_that_is_not_two_pads_is_refused():
    """Only passives are packed; an IC left out of the anchors is a
    placement someone forgot, not one for the packer to guess."""
    from kforge.board.place import pack

    layout = _layout({"U1": _ic(10, 10, [("1", "VDD", 1.2, 0)]),
                      "U2": _ic(5, 5, [("1", "A", 0, 0), ("2", "B", 1, 0), ("3", "C", 2, 0)])})  # fmt: skip
    with pytest.raises(ForgeError, match=r"U2.*anchor"):
        pack(layout, anchors={"U1"}, side="F")


def test_the_same_anchors_give_the_same_placement():
    from kforge.board.place import pack

    def run():
        layout = _layout({"U1": _ic(10, 10, [("1", "VDD", 1.2, 0), ("2", "EN", 0, 1.2)]),
                          "C1": _two_pad("VDD", "GND"), "R1": _two_pad("EN", "VDD"),
                          "C2": _two_pad("VDD", "GND")})  # fmt: skip
        return pack(layout, anchors={"U1"}, side="F").placements

    assert run() == run()


def test_placements_are_written_as_sync_reads_them(tmp_path):
    import tomllib

    from kforge.board.place import write_placements

    out = tmp_path / "pack.toml"
    write_placements(out, {"C2": (1.25, 2.5, 90.0, "B"), "C10": (3.0, 4.0, 0.0, "B")})
    data = tomllib.loads(out.read_text())["place"]
    assert data["C2"] == {"x": 1.25, "y": 2.5, "rot": 90.0, "side": "B"}
    assert list(data) == ["C2", "C10"]


def test_sync_reads_several_placement_files(tmp_path):
    """Anchors by hand in one file, the packed passives in another."""
    from kforge.cli import _read_placement_files

    a, b = tmp_path / "place.toml", tmp_path / "pack.toml"
    a.write_text("[place.U1]\nx = 1\ny = 2\n")
    b.write_text('[place.C1]\nx = 3\ny = 4\nrot = 90\nside = "B"\n')
    assert _read_placement_files([a, b]) == {
        "U1": (1.0, 2.0, 0.0, "F"), "C1": (3.0, 4.0, 90.0, "B"),
    }  # fmt: skip


def test_a_part_placed_by_two_files_is_refused(tmp_path):
    from kforge.cli import _read_placement_files

    a, b = tmp_path / "place.toml", tmp_path / "pack.toml"
    a.write_text("[place.C1]\nx = 1\ny = 2\n")
    b.write_text("[place.C1]\nx = 3\ny = 4\n")
    with pytest.raises(ForgeError, match="C1.*place.toml.*pack.toml"):
        _read_placement_files([a, b])


def test_pin_targets_parse_from_the_command_line():
    from kforge.cli import _parse_pins

    assert _parse_pins(["C9=U4:9", "R5=U4:6"]) == {"C9": ("U4", "9"), "R5": ("U4", "6")}
    with pytest.raises(ForgeError, match="REF=REF:PAD"):
        _parse_pins(["C9=U4"])


def test_only_a_via_that_reaches_the_side_is_in_the_way():
    """A laser via from F.Cu to In1.Cu never reaches the back; on an HDI
    board with hundreds of them, counting them as obstacles there left 39
    of 51 back-side passives with no spot at all."""
    from kforge.board.place import pack

    def board(via_sides):
        layout = _layout({"U1": _ic(10, 10, [("1", "VDD", 1.2, 0)]),
                          "C1": _two_pad("VDD", "GND")})  # fmt: skip
        # A wall of vias round the pin, everywhere a cap could go.
        layout.vias = [[11.2 + dx * 0.4, 10 + dy * 0.4, 0.3, via_sides]
                       for dx in range(-8, 9) for dy in range(-8, 9)
                       if (dx, dy) != (0, 0)]  # fmt: skip
        return layout

    blocked = pack(board(["F", "B"]), anchors={"U1"}, side="F", reach=3)
    assert blocked.unplaced == ["C1"]
    free = pack(board(["B"]), anchors={"U1"}, side="F", reach=3)
    assert "C1" in free.placements


def test_a_net_with_pins_far_apart_still_packs_beside_one():
    """Searched from the centroid of every pin on its nets, a cap on a rail
    with pins at both ends of a board looked in the empty middle; on ICARUS
    Rev A the boost converter's divider landed 12 mm from its pins. The
    search starts at each pin the part aims at instead."""
    from kforge.board.place import pack

    layout = _layout(
        {"U1": _ic(3, 10, [("1", "VLED", 1.2, 0)]),
         "U5": _ic(37, 10, [("4", "VLED", -1.2, 0)]),
         "C1": _two_pad("VLED", "GND")},
        outline=((0, 0), (40, 0), (40, 20), (0, 20)),
    )  # fmt: skip
    result = pack(layout, anchors={"U1", "U5"}, side="F", reach=5)
    ((x, y, rot, _),) = result.placements.values()
    pad = _pads_at(layout, "C1", x, y, rot)["1"]
    assert min(math.dist(pad, (4.2, 10)), math.dist(pad, (35.8, 10))) < 1.2


def test_a_part_with_one_pin_to_serve_goes_before_a_rail_s_bulk_caps():
    """Seven VLED bulk caps, packed first, took every spot beside a boost
    converter, and its feedback divider - which serves the one FB pin and
    nothing else - landed 12 mm away. The part with fewest pins it could
    serve is packed first."""
    from kforge.board.place import pack

    parts = {
        "U1": _ic(
            10,
            10,
            [
                ("1", "VLED", 1.2, 0.3),
                ("2", "FB", 1.2, -0.3),
                ("3", "VLED", -1.2, 0.3),
                ("4", "VLED", -1.2, -0.3),
            ],
        )
    }
    for i in range(1, 8):
        parts[f"C{i}"] = _two_pad("VLED", "GND")
    parts["R9"] = _two_pad("FB", "GND")
    # Room for a few parts beside the pins, no more.
    layout = _layout(
        parts, outline=((8.5, 7.5), (14.5, 7.5), (14.5, 12.5), (8.5, 12.5))
    )
    p = pack(layout, anchors={"U1"}, side="F").placements
    fb = _pads_at(layout, "R9", *p["R9"][:3])["1"]
    assert math.dist(fb, (11.2, 9.7)) < 1.2


@pytest.mark.kicad
@pytest.mark.parametrize("side", ["F", "B"])
@pytest.mark.parametrize("turn", [0, 90, 180, 270])
def test_layout_predicts_where_sync_puts_each_pad(tmp_path, side, turn):
    """The packer scores a spot from the pad offsets pcbnew reports for
    each side and turn. They must be where sync then puts the pads, or a
    cap packed against its pin lands with its pads the other way round."""
    from pathlib import Path

    from kforge.board import sync
    from kforge.board.place import board_layout

    fix = Path(__file__).parent / "fixtures"
    pcb = tmp_path / "small.kicad_pcb"
    sync(fix / "render" / "small.net", pcb, outline=fix / "board" / "outline.dxf",
         placements={"R1": (10.0, 10.0, 0.0, "F")})  # fmt: skip
    shape = board_layout(pcb).parts["R1"]["shapes"][side][str(turn)]
    sync(fix / "render" / "small.net", pcb, outline=fix / "board" / "outline.dxf",
         placements={"R1": (20.0, 15.0, float(turn), side)})  # fmt: skip
    placed = board_layout(pcb).parts["R1"]
    assert placed["side"] == side
    for pad in placed["pads"]:
        dx, dy = shape["pads"][pad["num"]]
        assert pad["pos"] == pytest.approx([20.0 + dx, 15.0 + dy], abs=1e-3)


def test_packing_keep_outs_come_from_a_drawing_and_keep_their_shape(tmp_path):
    """A keep-out that only steers the packer - the LED field a driver's
    passives must stay out of - must not become a board rule area, or DRC
    flags every LED inside it. It is read from the outline drawing."""
    from kforge.board.place import dxf_keepouts

    dxf = tmp_path / "o.dxf"
    dxf.write_text(
        "0\nSECTION\n2\nENTITIES\n"
        "0\nCIRCLE\n8\nFIELD\n10\n17\n20\n17\n40\n14.8\n"
        "0\nLINE\n8\nOTHER\n10\n0\n20\n0\n11\n1\n21\n0\n"
        "0\nENDSEC\n0\nEOF\n"
    )
    (poly,) = dxf_keepouts(dxf, "FIELD")
    assert len(poly) >= 32
    assert all(abs(math.hypot(x - 17, y - 17) - 14.8) < 1e-6 for x, y in poly)
    with pytest.raises(ForgeError, match="NONE"):
        dxf_keepouts(dxf, "NONE")


@pytest.mark.kicad
def test_a_packed_part_s_box_covers_pads_its_courtyard_misses(tmp_path):
    """Imported footprints drew the courtyard round the body only; packed
    by courtyard, a part's pads landed on its neighbour's. A part's packing
    box is its courtyard and its pads together."""
    import os
    import shutil
    from pathlib import Path

    from kforge.board import BUNDLED_FOOTPRINTS, sync
    from kforge.board.place import board_layout

    fix = Path(__file__).parent / "fixtures"
    stock = Path(os.environ.get("KICAD10_FOOTPRINT_DIR") or BUNDLED_FOOTPRINTS)
    lib = tmp_path / "t.pretty"
    lib.mkdir()
    fp = lib / "R_0603_1608Metric.kicad_mod"
    shutil.copy(stock / "Resistor_SMD.pretty" / fp.name, fp)
    # Courtyard round the body (1.6 x 0.8) only; the pads reach x +/-1.2.
    text = fp.read_text()
    assert text.count("(start -1.48 -0.73)") == 1  # the stock courtyard
    text = text.replace("(start -1.48 -0.73)", "(start -0.8 -0.4)")
    fp.write_text(text.replace("(end 1.48 0.73)", "(end 0.8 0.4)"))
    (tmp_path / "fp-lib-table").write_text(
        '(fp_lib_table (version 7) (lib (name "T") (type "KiCad") '
        '(uri "${KIPRJMOD}/t.pretty") (options "") (descr "")))'
    )
    net = tmp_path / "small.net"
    net.write_text((fix / "render" / "small.net").read_text().replace(
        '"Resistor_SMD:R_0603_1608Metric"', '"T:R_0603_1608Metric"'))  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(net, pcb, outline=fix / "board" / "outline.dxf",
         placements={"R1": (10.0, 10.0, 0.0, "F")})  # fmt: skip
    shape = board_layout(pcb).parts["R1"]["shapes"]["F"]["0"]
    x0, _, x1, _ = shape["box"]
    assert x0 <= -1.2 and x1 >= 1.2, shape["box"]


def test_a_locked_part_is_an_anchor_whether_or_not_it_is_named():
    """A two-pad part someone placed by hand and locked
    was packed like any other. Locked means it stays, and the rest pack
    around it."""
    from kforge.board.place import pack

    held = {**_two_pad("VDD", "GND"), "pos": [4.0, 4.0], "locked": True}
    layout = _layout({"U1": _ic(10, 10, [("1", "VDD", 1.2, 0), ("2", "GND", -1.2, 0)]),
                      "C1": _two_pad("VDD", "GND"), "C2": held})  # fmt: skip
    result = pack(layout, anchors={"U1"}, side="F")
    assert set(result.placements) == {"C1"}
    assert result.locked == ("C2",)
