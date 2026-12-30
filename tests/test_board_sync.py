"""kforge board sync: a netlist, an outline and a placement file in, a
.kicad_pcb out. The board is read back with kforge's own pure reader, never
with pcbnew, so the check does not trust the code it checks."""

import math
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

from kforge import ForgeError
from kforge.board import sync
from kforge.board.dxf import read_dxf
from kforge.model.from_pcb import load_pcb
from kforge.sch.netlist import load_netlist_file
from tests.typing_helpers import must

FIX = Path(__file__).parent / "fixtures"
SMALL = FIX / "render" / "small.net"
OUTLINE = FIX / "board" / "outline.dxf"


def test_dxf_reader_returns_each_entity_on_its_layer():
    ents = read_dxf(OUTLINE)
    assert sorted({e.layer for e in ents}) == [
        "KEEPOUT_MAGNET",
        "KEEPOUT_TALL",
        "OUTLINE",
    ]
    lines = [e for e in ents if e.kind == "line"]
    assert len(lines) == 4
    assert (lines[0].x1, lines[0].y1, lines[0].x2, lines[0].y2) == (0.0, 0.0, 40.0, 0.0)
    (arc,) = [e for e in ents if e.kind == "arc"]
    assert (arc.cx, arc.cy, arc.r, arc.start_deg, arc.end_deg) == (
        20.0,
        15.0,
        5.0,
        0.0,
        90.0,
    )
    (circle,) = [e for e in ents if e.kind == "circle"]
    assert (circle.cx, circle.cy, circle.r) == (6.0, 6.0, 4.0)


def test_dxf_reader_refuses_an_entity_it_cannot_draw(tmp_path):
    bad = tmp_path / "bad.dxf"
    bad.write_text(
        "  0\nSECTION\n  2\nENTITIES\n  0\nSPLINE\n  8\nOUTLINE\n  0\nENDSEC\n  0\nEOF\n"
    )
    with pytest.raises(ForgeError, match="SPLINE"):
        read_dxf(bad)


def _nets_by_pad(design):
    return {
        (p.ref, land.number): land.net
        for p in design.parts.values()
        for land in p.lands
        if land.net
    }


@pytest.mark.kicad
def test_new_board_has_every_part_and_every_pad_on_its_net(tmp_path):
    pcb = tmp_path / "small.kicad_pcb"
    report = sync(SMALL, pcb, copper_layers=4, thickness_mm=0.8)
    design = load_pcb(pcb)
    netlist = load_netlist_file(SMALL)
    assert set(design.parts) == set(netlist.components)
    for p in design.parts.values():
        assert p.footprint == netlist.components[p.ref].footprint
    # Every net, KiCad's unconnected-(...) ones included: KiCad's own parity
    # check expects a free pin to carry one.
    want = {node: net.name.lstrip("/") for net in netlist.nets for node in net.nodes}
    got = {k: v.lstrip("/") for k, v in _nets_by_pad(design).items()}
    assert got == want
    assert design.parts["U1"].lcsc == "C46749"
    text = pcb.read_text()
    assert '"http://www.ti.com/lit/ds/symlink/ne555.pdf"' in text
    assert design.stackup.copper_layers == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    assert design.stackup.board_thickness_mm == pytest.approx(0.8)
    assert sorted(report.added) == sorted(netlist.components)


@pytest.mark.kicad
@pytest.mark.pcbnew  # KiCad 11.0.0-rc1 sets footprint text without its angle, so sync refuses the second sync (fixed after rc1)
def test_resync_keeps_positions_replaces_changed_footprints_removes_stale(tmp_path):
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, placements={"R2": (10.0, 5.0, 90.0, "F")})
    before = load_pcb(pcb).parts

    changed = tmp_path / "changed.net"
    text = SMALL.read_text()
    text = text.replace(
        '(comp (ref "R1")\n\t\t\t(value "10k")\n\t\t\t(footprint "Resistor_SMD:R_0603_1608Metric")',
        '(comp (ref "R1")\n\t\t\t(value "10k")\n\t\t\t(footprint "Resistor_SMD:R_0402_1005Metric")',
    )
    assert "R_0402_1005Metric" in text
    changed.write_text(text)
    sync(changed, pcb, placements={"R1": (20.0, 5.0, 0.0, "F")})
    report = sync(changed, pcb)
    after = load_pcb(pcb).parts

    assert after["R1"].footprint == "Resistor_SMD:R_0402_1005Metric"
    # R2 was placed on the first sync and not named since: it stays put.
    assert (after["R2"].x_mm, after["R2"].y_mm) == (
        before["R2"].x_mm,
        before["R2"].y_mm,
    )
    assert after["R2"].rotation_deg == 90.0
    assert report.added == [] and report.removed == [] and report.replaced == []


@pytest.mark.kicad
@pytest.mark.pcbnew  # KiCad 11.0.0-rc1 sets footprint text without its angle, so sync refuses (fixed after rc1)
def test_an_update_keeps_every_field_where_it_was(tmp_path):
    """Fields turned away from their parts (J1's and R1's references level
    on the board, J1's value at 45, U1's on the back) stay where they are
    when sync changes the parts' values, and the values change."""
    from kforge.board.sync_plan import read_board

    pcb = tmp_path / "fields.kicad_pcb"
    pcb.write_bytes((FIX / "kicad11" / "fields-10.kicad_pcb").read_bytes())
    before = {f.ref: f for f in read_board(pcb).footprints}
    sync(FIX / "kicad11" / "fields.net", pcb)
    after = {f.ref: f for f in read_board(pcb).footprints}
    assert (after["J1"].value, after["U1"].value) == ("CONN4", "NE555")
    for ref in ("J1", "R1", "U1"):
        was = {k: v for k, v in before[ref].labels.items() if k != "LCSC"}
        assert {k: after[ref].labels[k] for k in was} == was


@pytest.mark.kicad
def test_resync_removes_a_stale_part_and_still_updates_the_rest(tmp_path):
    """Removing a footprint corrupts SWIG's type registry for the rest of
    the process, so a sync that removed a stale part first and then set the
    fields of every other part died with 'SwigPyObject has no attribute'."""
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb)
    text = SMALL.read_text()
    start = text.index('(comp (ref "C1")')
    end = text.index("(comp ", start + 1)
    fewer = tmp_path / "fewer.net"
    fewer.write_text(text[:start] + text[end:])
    report = sync(fewer, pcb)
    parts = load_pcb(pcb).parts
    assert report.removed == ["C1"]
    assert "C1" not in parts
    assert {"C2", "D1", "J1", "R1", "R2", "R3", "U1"} <= set(parts)


@pytest.mark.kicad
@pytest.mark.pcbnew  # KiCad 11.0.0-rc1 sets footprint text without its angle, so sync refuses (fixed after rc1)
def test_resync_replaces_a_changed_footprint_on_the_back_and_keeps_it_there(tmp_path):
    """A part on B.Cu whose footprint changes is replaced on its side, in its
    place. The replacement used to be flipped before it was on the board,
    and pcbnew segfaults flipping a footprint that belongs to no board."""
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, placements={"R1": (20.0, 5.0, 90.0, "B")})
    before = load_pcb(pcb).parts["R1"]
    assert before.side == "B"

    changed = tmp_path / "changed.net"
    text = SMALL.read_text().replace(
        '(comp (ref "R1")\n\t\t\t(value "10k")\n\t\t\t(footprint "Resistor_SMD:R_0603_1608Metric")',
        '(comp (ref "R1")\n\t\t\t(value "10k")\n\t\t\t(footprint "Resistor_SMD:R_0402_1005Metric")',
    )
    assert "R_0402_1005Metric" in text
    changed.write_text(text)
    report = sync(changed, pcb)
    after = load_pcb(pcb).parts["R1"]

    assert report.replaced == ["R1"]
    assert after.footprint == "Resistor_SMD:R_0402_1005Metric"
    assert after.side == "B"
    assert (after.x_mm, after.y_mm) == (before.x_mm, before.y_mm)
    assert after.rotation_deg == before.rotation_deg

    # A placement on the sync that replaces a part moves the new footprint,
    # not the old one, which shares its reference until it is removed.
    sync(SMALL, pcb, placements={"R1": (25.0, 8.0, 0.0, "B")})
    moved = load_pcb(pcb).parts["R1"]
    assert moved.footprint == "Resistor_SMD:R_0603_1608Metric"
    assert (moved.x_mm, moved.y_mm) != (after.x_mm, after.y_mm)


@pytest.mark.kicad
def test_outline_and_placements_use_the_drawing_frame(tmp_path):
    """The DXF's own frame (mm, y up, its origin at the bottom-left) is the
    frame placements are written in, so a mechanical model and a placement
    file agree without anyone converting coordinates by hand."""
    pcb = tmp_path / "small.kicad_pcb"
    sync(
        SMALL,
        pcb,
        outline=OUTLINE,
        layer_map={
            "OUTLINE": "Edge.Cuts",
            "KEEPOUT_TALL": "User.1",
            "KEEPOUT_MAGNET": "User.2",
        },
        placements={"U1": (30.0, 20.0, 0.0, "F"), "R1": (5.0, 5.0, 0.0, "B")},
    )
    design = load_pcb(pcb)
    box = design.outline
    assert box is not None
    assert box.max_x_mm - box.min_x_mm == pytest.approx(40.0)
    assert box.max_y_mm - box.min_y_mm == pytest.approx(30.0)
    u1 = design.parts["U1"]
    # Drawing (30, 20) is 30 right of the outline's left edge and 20 up from
    # its bottom edge; KiCad's y grows downwards.
    assert u1.x_mm - box.min_x_mm == pytest.approx(30.0)
    assert box.max_y_mm - u1.y_mm == pytest.approx(20.0)
    r1 = design.parts["R1"]
    assert r1.side == "B"
    text = pcb.read_text()
    assert '(layer "User.1")' in text and '(layer "User.2")' in text


@pytest.mark.kicad
def test_refuses_a_footprint_no_library_has(tmp_path):
    bad = tmp_path / "bad.net"
    bad.write_text(SMALL.read_text().replace("R_0603_1608Metric", "R_NOPE", 1))
    with pytest.raises(ForgeError, match="R_NOPE"):
        sync(bad, tmp_path / "x.kicad_pcb")


@pytest.mark.kicad
def test_refuses_a_placement_for_a_part_not_in_the_netlist(tmp_path):
    with pytest.raises(ForgeError, match="Q99"):
        sync(SMALL, tmp_path / "x.kicad_pcb", placements={"Q99": (0.0, 0.0, 0.0, "F")})


@pytest.mark.kicad
def test_cli_syncs_with_a_placement_file(tmp_path, capsys):
    from kforge.cli import main

    place = tmp_path / "place.toml"
    place.write_text(
        '[place.U1]\nx = 30\ny = 20\nrot = 90\n\n[place.R1]\nx = 5\ny = 5\nside = "B"\n'
    )
    pcb = tmp_path / "small.kicad_pcb"
    rc = main(
        [
            "board",
            "sync",
            "--netlist",
            str(SMALL),
            "--pcb",
            str(pcb),
            "--outline",
            str(OUTLINE),
            "--layer",
            "OUTLINE=Edge.Cuts",
            "--place",
            str(place),
            "--copper-layers",
            "4",
            "--thickness",
            "0.8",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "placed      2  R1 U1" in out
    design = load_pcb(pcb)
    assert design.parts["U1"].rotation_deg == 90.0
    assert design.parts["R1"].side == "B"


def test_cli_refuses_a_placement_without_coordinates(tmp_path):
    from kforge.cli import _read_placements

    place = tmp_path / "place.toml"
    place.write_text("[place.U1]\nx = 3\n")
    with pytest.raises(ForgeError, match=r"\[place.U1\] has no y"):
        _read_placements(place)


@pytest.mark.kicad
def test_refresh_reloads_a_changed_library_footprint_and_keeps_its_place(
    tmp_path, stock_footprints
):
    """A library fix must reach the board without rebuilding it: a rebuilt
    board loses everything set only in the board file, such as its stackup."""
    import shutil

    stock = stock_footprints
    lib = tmp_path / "t.pretty"
    lib.mkdir()
    shutil.copy(stock / "Resistor_SMD.pretty" / "R_0603_1608Metric.kicad_mod", lib)
    (tmp_path / "fp-lib-table").write_text(
        '(fp_lib_table (version 7) (lib (name "T") (type "KiCad") (uri "${KIPRJMOD}/t.pretty") (options "") (descr "")))'
    )
    net = tmp_path / "small.net"
    net.write_text(
        SMALL.read_text().replace(
            '"Resistor_SMD:R_0603_1608Metric"', '"T:R_0603_1608Metric"'
        )
    )
    pcb = tmp_path / "small.kicad_pcb"
    sync(net, pcb, placements={"R1": (10.0, 5.0, 90.0, "F")})
    before = load_pcb(pcb).parts["R1"]

    fp = lib / "R_0603_1608Metric.kicad_mod"
    fp.write_text(fp.read_text().replace("(size 0.8 0.95)", "(size 0.9 1.0)"))
    assert sync(net, pcb).replaced == []  # without refresh, the copy stays
    report = sync(net, pcb, refresh=True)
    after = load_pcb(pcb).parts["R1"]

    assert "R1" in report.replaced
    assert {(land.size_x_mm, land.size_y_mm) for land in after.lands} == {(0.9, 1.0)}
    assert (after.x_mm, after.y_mm, after.rotation_deg) == (
        before.x_mm,
        before.y_mm,
        90.0,
    )
    assert {land.net for land in after.lands} == {land.net for land in before.lands}


@pytest.mark.kicad
def test_keeps_library_bom_attributes_and_keeps_dnp_parts_out_of_assembly(tmp_path):
    """A test pad's footprint excludes itself from the BOM and the position
    files; the netlist saying nothing must not undo that. A part marked DNP
    stays in the BOM, marked DNP, as KiCad's schematic-parity check expects,
    but is not placed, so it is kept out of the position files."""
    tp = (
        '(comp (ref "TP1")\n\t\t\t(value "TestPoint")\n'
        '\t\t\t(footprint "TestPoint:TestPoint_Pad_D1.0mm")\n'
        '\t\t\t(libsource (lib "Connector") (part "TestPoint"))\n'
        '\t\t\t(sheetpath (names "/") (tstamps "/")))\n\t\t'
    )
    text = SMALL.read_text().replace('(comp (ref "J1")', tp + '(comp (ref "J1")', 1)
    text = text.replace(
        '(comp (ref "R3")\n\t\t\t(value "330")\n\t\t\t(footprint "Resistor_SMD:R_0603_1608Metric")',
        '(comp (ref "R3")\n\t\t\t(value "330")\n\t\t\t(footprint "Resistor_SMD:R_0603_1608Metric")\n\t\t\t(property (name "dnp"))',
    )
    assert '(property (name "dnp"))' in text
    net = tmp_path / "small.net"
    net.write_text(text)
    pcb = tmp_path / "small.kicad_pcb"
    sync(net, pcb)
    parts = load_pcb(pcb).parts
    assert parts["TP1"].in_bom is False and parts["TP1"].exclude_from_pos is True
    assert parts["R3"].in_bom is True and parts["R3"].exclude_from_pos is True
    assert parts["R2"].in_bom is True and parts["R2"].exclude_from_pos is False


_R3 = (
    '(comp (ref "R3")\n\t\t\t(value "330")\n'
    '\t\t\t(footprint "Resistor_SMD:R_0603_1608Metric")'
)


@pytest.mark.kicad
def test_a_part_fitted_again_goes_back_into_the_position_files(tmp_path):
    """Sync only ever switched the exclusions on. Mark R3
    do-not-populate, sync, clear the mark, sync: it stayed out of the
    position files, so the BOM ordered a part that no placement file placed."""
    fitted = SMALL.read_text()
    assert fitted.count(_R3) == 1
    unfitted = fitted.replace(_R3, _R3 + '\n\t\t\t(property (name "dnp"))')
    net, pcb = tmp_path / "small.net", tmp_path / "small.kicad_pcb"

    net.write_text(unfitted)
    sync(net, pcb)
    r3 = load_pcb(pcb).parts["R3"]
    assert (r3.dnp, r3.exclude_from_pos) == (True, True)

    net.write_text(fitted)
    sync(net, pcb)
    r3 = load_pcb(pcb).parts["R3"]
    assert (r3.dnp, r3.exclude_from_pos, r3.in_bom) == (False, False, True)


@pytest.mark.kicad
def test_a_kept_footprint_keeps_its_librarys_own_exclusions(tmp_path):
    """Clearing the flags on a kept part must not clear what its library
    footprint says of itself: a test pad is never bought or placed."""
    tp = (
        '(comp (ref "TP1")\n\t\t\t(value "TestPoint")\n'
        '\t\t\t(footprint "TestPoint:TestPoint_Pad_D1.0mm")\n'
        '\t\t\t(libsource (lib "Connector") (part "TestPoint"))\n'
        '\t\t\t(sheetpath (names "/") (tstamps "/")))\n\t\t'
    )
    net, pcb = tmp_path / "small.net", tmp_path / "small.kicad_pcb"
    net.write_text(
        SMALL.read_text().replace('(comp (ref "J1")', tp + '(comp (ref "J1")', 1)
    )
    sync(net, pcb)
    sync(net, pcb)  # TP1 is kept, not reloaded
    tp1 = load_pcb(pcb).parts["TP1"]
    assert (tp1.in_bom, tp1.exclude_from_pos) == (False, True)


@pytest.mark.kicad
def test_planes_fill_and_keepouts_block_copper(tmp_path):
    """--zone pours a net over the whole outline on one layer and fills it;
    --keepout turns a DXF layer's extent into a no-copper rule area on every
    copper layer. A second sync replaces kforge's zones, never stacks them."""
    pcb = tmp_path / "small.kicad_pcb"
    kw: dict[str, Any] = {
        "outline": OUTLINE,
        "layer_map": {"OUTLINE": "Edge.Cuts"},
        "copper_layers": 4,
        "zones": {"GND": "In1.Cu", "+5V": "F.Cu,B.Cu"},
        "power_layers": ["In1.Cu"],
        "keepouts": ["KEEPOUT_TALL"],
    }
    sync(SMALL, pcb, **kw)
    sync(SMALL, pcb, **kw)
    design = load_pcb(pcb)
    planes = [z for z in design.zone_outlines if z.net == "GND"]
    assert [z.layers for z in planes] == [("In1.Cu",)] and planes[0].is_filled
    assert sum(z.is_keepout for z in design.zone_outlines) == 1
    # One zone may pour a net on several layers: NET=F.Cu,B.Cu.
    outer = [z for z in design.zone_outlines if z.net == "+5V"]
    assert [sorted(z.layers) for z in outer] == [["B.Cu", "F.Cu"]]
    assert any(z.net == "GND" and z.layer == "In1.Cu" for z in design.zones)
    text = pcb.read_text()
    assert text.count('(name "kforge:keepout:KEEPOUT_TALL")') == 1
    assert "(keepout" in text and "(tracks not_allowed)" in text
    # A plane layer is typed power, so a router keeps its tracks off it.
    assert '"In1.Cu" power)' in text
    # pcbnew's zone defaults are 0.5 mm clearance, thermal gap and spoke:
    # coarse for 0.4 mm pitch parts. On dyad.ink's main board they left four
    # GND fill necks under 0.1 mm and nine single-spoke thermals.
    import re

    planes = re.findall(r'\(name "kforge:plane:[^"]*"\).*?\(polygon', text, re.DOTALL)
    assert len(planes) == 2
    for block in planes:
        assert "(clearance 0.25)" in block
        assert re.search(r"\(thermal_gap 0.25\)\s*\(thermal_bridge_width 0.25\)", block)


@pytest.mark.kicad
def test_pours_are_filled_as_kforge_toml_sets_them(tmp_path):
    """ICARUS Rev B's 0.10 mm tracks left no room for a 0.25 mm pour, and
    it needed a script of its own after every sync (2026-12-29). The table
    sets each zone, a net's own over the rest, and joins named pads whole.
    A second sync finds nothing to change."""
    from kforge.board.pour import pour_config

    pcb = tmp_path / "small.kicad_pcb"
    kw: dict[str, Any] = {
        "outline": OUTLINE,
        "layer_map": {"OUTLINE": "Edge.Cuts"},
        "zones": {"GND": "F.Cu", "+5V": "B.Cu"},
        "pour": pour_config(
            {
                "clearance_mm": 0.1, "min_width_mm": 0.11, "thermal_gap_mm": 0.12,
                "spoke_mm": 0.2, "solid": ["U1:1"],
                "nets": {"+5V": {"clearance_mm": 0.3}},
            }
        ),
    }  # fmt: skip
    sync(SMALL, pcb, **kw)
    first = pcb.read_bytes()
    sync(SMALL, pcb, **kw)
    assert pcb.read_bytes() == first
    text = pcb.read_text()
    for net, clearance in (("GND", "0.1"), ("+5V", "0.3")):
        at = text.index(f'(name "kforge:plane:{net}")')
        zone = text[at : text.index("(polygon", at)]
        assert f"(clearance {clearance})" in zone
        assert "(min_thickness 0.11)" in zone
        assert "(thermal_gap 0.12)" in zone
        assert "(thermal_bridge_width 0.2)" in zone
    assert text.count("(zone_connect 2)") == 1
    # The reload is what gives the pad back its library's own join.
    kw["pour"] = None
    sync(SMALL, pcb, refresh=True, **kw)
    assert "(zone_connect 2)" not in pcb.read_text()


@pytest.mark.kicad
def test_board_sync_reads_the_boards_own_pour_table(tmp_path, capsys):
    """[boards.<name>.pour] stands in for [board.pour] on that board."""
    from kforge.cli import main

    (tmp_path / "main").mkdir()
    pcb = tmp_path / "main" / "small.kicad_pcb"
    (tmp_path / "kforge.toml").write_text(
        "[board.pour]\nclearance_mm = 0.4\n[boards.main.pour]\nclearance_mm = 0.15\n"
    )
    args = ["board", "sync", "--netlist", str(SMALL), "--pcb", str(pcb),
            "--outline", str(OUTLINE), "--zone", "GND=B.Cu",
            "--repo", str(tmp_path)]  # fmt: skip
    assert main(args) == 0
    text = pcb.read_text()
    assert "(clearance 0.15)" in text[text.index('(name "kforge:plane:GND")') :]


def test_a_pour_setting_for_a_net_the_netlist_lacks_is_refused(tmp_path):
    from kforge.board.pour import pour_config

    pcb = tmp_path / "small.kicad_pcb"
    with pytest.raises(ForgeError, match="nets names GDN"):
        sync(SMALL, pcb, pour=pour_config({"nets": {"GDN": {"clearance_mm": 0.1}}}))
    assert not pcb.exists()


@pytest.mark.kicad
def test_pours_fill_a_drawn_outline_above_the_planes(tmp_path):
    """pours draws a net's copper over an outline of its own, in the
    outline drawing's frame: the battery path's pour between a connector
    and a charger, where the router's tracks fall short (dyad.ink Rev B,
    2026-12-12). It sits above the planes, joins pads solidly, fills, and a
    second sync replaces it."""
    import re

    pcb = tmp_path / "small.kicad_pcb"
    kw: dict[str, Any] = {
        "outline": OUTLINE,
        "layer_map": {"OUTLINE": "Edge.Cuts"},
        "zones": {"GND": "F.Cu"},
        "pours": [
            {
                "net": "+5V",
                "layers": ["F.Cu"],
                "outline": [[2, 2], [12, 2], [12, 6], [2, 6]],
            }
        ],
    }
    sync(SMALL, pcb, **kw)
    sync(SMALL, pcb, **kw)
    design = load_pcb(pcb)
    pours = [z for z in design.zone_outlines if z.net == "+5V"]
    assert len(pours) == 1 and pours[0].layers == ("F.Cu",) and pours[0].is_filled
    text = pcb.read_text()
    (block,) = re.findall(
        r'\(zone\b(?:(?!\(zone\b).)*?\(name "kforge:pour:\+5V"\).*?\(polygon\s*\(pts(.*?)\)\s*\)',
        text,
        re.DOTALL,
    )
    zone = text[
        text.index('(name "kforge:pour:+5V")') - 400 : text.index(
            '(name "kforge:pour:+5V")'
        )
        + 400
    ]
    assert re.search(r"\(priority 1\)", zone)
    assert re.search(r"\(connect_pads yes", zone)
    xs = [float(x) for x in re.findall(r"\(xy ([-\d.]+) [-\d.]+\)", block)]
    ys = [float(y) for y in re.findall(r"\(xy [-\d.]+ ([-\d.]+)\)", block)]
    assert (round(max(xs) - min(xs), 3), round(max(ys) - min(ys), 3)) == (10.0, 4.0)


def test_pours_refuse_an_outline_of_under_three_points(tmp_path):
    with pytest.raises(ForgeError, match="three points"):
        sync(
            SMALL,
            tmp_path / "x.kicad_pcb",
            outline=OUTLINE,
            pours=[{"net": "+5V", "layers": ["F.Cu"], "outline": [[0, 0], [1, 1]]}],
        )


@pytest.mark.kicad
def test_parts_keepouts_block_footprints_loop_by_loop(tmp_path):
    """--parts-keepout turns each closed loop on a DXF layer into its own
    rule area that refuses footprints and allows copper: the corridor an FPC
    lies in over a board's component side. dyad.ink's panel FPC corridor is a
    T (wide section, then the narrow tail), and one box round both would
    have kept parts off the corners beside the tail."""
    from kforge.sexpr import parse

    pcb = tmp_path / "small.kicad_pcb"
    kw: dict[str, Any] = {
        "outline": FIX / "board" / "parts_keepout.dxf",
        "layer_map": {"OUTLINE": "Edge.Cuts"},
        "parts_keepouts": ["KEEPOUT_PARTS"],
    }
    sync(SMALL, pcb, **kw)
    sync(SMALL, pcb, **kw)
    areas = []
    for zone in parse(pcb.read_text()).all("zone"):
        name = zone.first("name")
        if name is None or name.atom() != "kforge:parts-keepout:KEEPOUT_PARTS":
            continue
        pts = zone.need("polygon").need("pts").all("xy")
        xs = [float(p.atoms()[0]) for p in pts]
        ys = [float(p.atoms()[1]) for p in pts]
        rules = zone.need("keepout")
        areas.append(
            (
                round(max(xs) - min(xs), 3),
                round(max(ys) - min(ys), 3),
                rules.need("footprints").atom(),
                rules.need("tracks").atom(),
                rules.need("vias").atom(),
                rules.need("copperpour").atom(),
            )
        )
    assert sorted(areas) == [
        (10.0, 6.0, "not_allowed", "allowed", "allowed", "allowed"),
        (20.0, 7.0, "not_allowed", "allowed", "allowed", "allowed"),
    ]


@pytest.mark.kicad
def test_a_parts_keepout_does_not_reach_the_router(tmp_path, monkeypatch):
    """KiCad's export writes a rule area that refuses only footprints as a
    copper keep-out, so the router would not run under an FPC corridor
    that allows tracks (MRBP v3, 2026-10-15). It is left out of the
    router's input; a keep-out that refuses copper still goes."""
    pcb = tmp_path / "small.kicad_pcb"
    sync(
        SMALL, pcb, outline=FIX / "board" / "parts_keepout.dxf",
        layer_map={"OUTLINE": "Edge.Cuts"}, parts_keepouts=["KEEPOUT_PARTS"],
        keepouts=["KEEPOUT_PARTS"],
    )  # fmt: skip
    dsn = _router_input(tmp_path, pcb, monkeypatch)
    keepouts = [ln for ln in dsn.splitlines() if "(keepout" in ln]
    # Only the copper keep-out, the layer's extent on each copper layer;
    # the parts keep-out's two loops on two layers made it 6.
    assert len(keepouts) == 2
    assert "kforge:parts-keepout" in pcb.read_text()  # the board keeps it


@pytest.mark.kicad
def test_the_same_sync_gives_the_same_board(tmp_path):
    """KiCad gives each new item a random id, writes items in id order and
    hands them to the router in that order: two syncs of one netlist routed
    differently (MRBP v3, 2026-10-15). Freerouting repeats exactly on the
    same input, so the board must too."""
    placements = {"J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F")}
    boards = []
    for name in ("a", "b"):
        pcb = tmp_path / f"{name}.kicad_pcb"
        sync(SMALL, pcb, outline=OUTLINE, placements=placements, zones={"GND": "B.Cu"})
        boards.append(pcb.read_text())
    assert boards[0] == boards[1]


@pytest.mark.kicad
def test_a_second_sync_gives_no_id_twice(tmp_path):
    """The ids follow from the board as it is on disk, so a sync onto a
    board the same sync made does not hand out its ids again."""
    import re

    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE, zones={"GND": "B.Cu"})
    sync(
        SMALL, pcb, outline=OUTLINE, placements={"R3": (25.0, 22.0, 90.0, "F")},
        zones={"GND": "B.Cu"},
    )  # fmt: skip
    ids = re.findall(r'\(uuid "([^"]+)"\)', pcb.read_text())
    assert ids and len(ids) == len(set(ids))


@pytest.mark.kicad
def test_parts_keepout_refuses_a_layer_with_an_open_loop(tmp_path):
    """A loop that does not close has no inside to keep parts out of."""
    dxf = tmp_path / "open.dxf"
    text = (FIX / "board" / "parts_keepout.dxf").read_text()
    # Drop the last side of the second keep-out rectangle.
    cut = text.rfind("  0\nLINE")
    dxf.write_text(text[:cut] + "  0\nENDSEC\n  0\nEOF\n")
    with pytest.raises(ForgeError, match="KEEPOUT_PARTS.*not closed"):
        sync(
            SMALL,
            tmp_path / "small.kicad_pcb",
            outline=dxf,
            layer_map={"OUTLINE": "Edge.Cuts"},
            parts_keepouts=["KEEPOUT_PARTS"],
        )


@pytest.mark.kicad
def test_sync_prints_no_netlist_field_on_the_silkscreen(tmp_path):
    """sync copies every netlist field (LCSC, MPN, SKiDL's source line) onto
    its footprint. pcbnew adds a new field visible on the silkscreen at the
    footprint's origin: on dyad.ink's main board that was 466 labels piled on
    the parts. KiCad's own Update PCB adds them hidden; so does sync."""
    import re

    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE)
    shown = [
        m.group(1)
        for m in re.finditer(
            r'\(property "([^"]+)" "[^"]*"(.*?)\(effects', pcb.read_text(), re.DOTALL
        )
        if m.group(1) != "Reference"
        and "SilkS" in m.group(2)
        and "(hide yes)" not in m.group(2)
    ]
    assert shown == []


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_labels_clear_the_silkscreen_or_go_to_fab(tmp_path):
    """Packed parts leave their library-default reference labels on each
    other's pads and outlines. labels moves each to a spot clear of pads,
    silkscreen, other labels and the edge, at the fab's minimum text size, or
    to the Fab layer when no spot fits. dyad.ink's main board had about 190
    such findings."""
    from kforge.board import labels
    from kforge.kicad import drc_json

    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (10.0, 24.2, 0.0, "F"),
        "R3": (11.9, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE, placements=placements)

    def ref_findings():
        return [
            v for v in drc_json(pcb)["violations"]
            if v["type"].startswith("silk")
            and any(i["description"].startswith("Reference") for i in v["items"])
        ]  # fmt: skip

    assert ref_findings()
    report = labels(pcb)
    assert ref_findings() == []
    assert report.placed + len(report.fab) == len(placements)
    assert report.placed >= 5
    text = pcb.read_text()
    assert "(size 1 1)" in text and "(thickness 0.15)" in text


def _labels_and_pads(pcb):
    """Each footprint's pad centre and reference label: {ref: (pad, label,
    layer)}, for parts with one pad at the footprint's own position."""
    import re

    out = {}
    for m in re.finditer(
        r'\(footprint "TestPoint.*?\n\t\)', pcb.read_text(), re.DOTALL
    ):
        block = m.group(0)
        at = re.search(r"\n\t\t\(at ([-\d.]+) ([-\d.]+)", block)
        ref = re.search(
            r'\(property "Reference" "([^"]+)"\s*\(at ([-\d.]+) ([-\d.]+)[^)]*\)\s*'
            r'\(layer "([^"]+)"',
            block,
        )
        assert at is not None and ref is not None
        fx, fy = float(at.group(1)), float(at.group(2))
        label = (fx + float(ref.group(2)), fy + float(ref.group(3)))
        out[ref.group(1)] = ((fx, fy), label, ref.group(4))
    return out


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_label_is_never_nearer_a_neighbours_pad_than_its_own(tmp_path):
    """A row of test points 2.54 mm apart under the board's top edge: with
    no room above, each label slid along the row until it was clear, and
    TP3's came to rest beside TP4. The silkscreen then named the wrong
    pads, on the row someone probes by its labels."""
    import math

    from kforge.board import labels

    pcb = tmp_path / "tp.kicad_pcb"
    row = {f"TP{i + 1}": (10.0 + i * 2.54, 28.2, 0.0, "F") for i in range(4)}
    sync(FIX / "board" / "testpoints.net", pcb, outline=OUTLINE, placements=row)
    report = labels(pcb)

    found = _labels_and_pads(pcb)
    assert sorted(found) == ["TP1", "TP2", "TP3", "TP4"]
    on_silk = {r: v for r, v in found.items() if v[2] == "F.SilkS"}
    assert sorted(set(found) - set(on_silk)) == report.fab
    for ref, (_, label, _) in on_silk.items():
        nearest = min(found, key=lambda other: math.dist(label, found[other][0]))
        assert nearest == ref, f"{ref}'s label sits nearest {nearest}'s pad"
    # Turned on end there is room under each pad, so none needs the Fab layer.
    assert report.fab == []


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_unroute_can_take_out_only_the_named_nets(tmp_path):
    """Moving one connector should not cost a whole board's routing: unroute
    --net takes out that connector's nets, locked or not, and leaves the
    rest for the router to keep."""
    import subprocess

    from kforge.board import kicad_python, unroute

    pcb = _small_4layer(tmp_path)
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "M = pcbnew.FromMM\n"
        "for net, y, locked in (('GND', 30, False), ('+5V', 32, False), ('+5V', 34, True)):\n"
        "    t = pcbnew.PCB_TRACK(b); t.SetLayer(pcbnew.F_Cu); t.SetWidth(M(0.2))\n"
        "    t.SetStart(pcbnew.VECTOR2I(M(22), M(y))); t.SetEnd(pcbnew.VECTOR2I(M(26), M(y)))\n"
        "    t.SetNet(b.FindNet(net)); t.SetLocked(locked); b.Add(t)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    unroute(pcb, nets=["+5V"])
    text = pcb.read_text()
    assert text.count("(segment") == 1
    assert '(net "GND")' in text.split("(segment", 1)[1].split("\n\t)", 1)[0]


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_clean_removes_dangling_tracks(tmp_path):
    """Moving a connector leaves the stubs that met its old pads. clean
    takes out every track KiCad's DRC calls dangling, as it does vias."""
    import subprocess

    from kforge.board import clean, kicad_python
    from kforge.kicad import drc_json

    pcb = _small_4layer(tmp_path)
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "M = pcbnew.FromMM\n"
        "t = pcbnew.PCB_TRACK(b); t.SetLayer(pcbnew.F_Cu); t.SetWidth(M(0.2))\n"
        "t.SetStart(pcbnew.VECTOR2I(M(22), M(30))); t.SetEnd(pcbnew.VECTOR2I(M(26), M(30)))\n"
        "t.SetNet(b.FindNet('+5V')); b.Add(t)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)

    def dangling():
        return [v for v in drc_json(pcb)["violations"] if v["type"] == "track_dangling"]

    assert dangling()
    report = clean(pcb)
    assert report.tracks == 1
    assert dangling() == []
    assert pcb.read_text().count("(segment") == 0


@pytest.mark.kicad
def test_creating_a_board_keeps_the_project_file(tmp_path):
    """Design rules and net classes live in the .kicad_pro. Creating a new
    board beside one wrote KiCad's defaults over it: dyad.ink's half-b lost
    every rule it had just been given, and PCB-ARMED read DRC as disarmed."""
    import json

    pro = tmp_path / "small.kicad_pro"
    pro.write_text(json.dumps({
        "board": {"design_settings": {"rules": {"min_clearance": 0.123}}},
        "meta": {"filename": "small.kicad_pro", "version": 3},
    }))  # fmt: skip
    sync(SMALL, tmp_path / "small.kicad_pcb", outline=OUTLINE)
    rules = json.loads(pro.read_text())["board"]["design_settings"]["rules"]
    assert rules["min_clearance"] == 0.123


def _declare_via_in_pad(pcb, tmp_path):
    """Declare the board's vias plugged and capped, as a via-in-pad build."""
    import subprocess

    from kforge.board import kicad_python

    script = tmp_path / "declare.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "ds = b.GetDesignSettings()\n"
        "ds.m_PlugViasFront = True; ds.m_PlugViasBack = True\n"
        "ds.m_CapVias = True; ds.m_FillVias = True\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_puts_a_via_in_a_pad_only_as_a_last_resort(tmp_path):
    """Albert (dyad.ink, 2026-09-27): via-in-pad where there is no other
    choice, on a board built with plugged and capped vias. With no room
    around a pad (a 0.1 mm search here) stitch refuses, unless the board
    declares that build; then it drops the via in the pad itself."""
    from kforge.board import stitch
    from kforge.model.vias import vias_in_pads

    pcb = _small_4layer(tmp_path)
    refused = stitch(pcb, ["GND"], search_mm=0.1)
    assert refused.unplaced and vias_in_pads(load_pcb(pcb)) == ()

    declared = tmp_path / "declared"
    declared.mkdir()
    pcb = _small_4layer(declared)
    _declare_via_in_pad(pcb, tmp_path)
    report = stitch(pcb, ["GND"], search_mm=0.1)
    assert not [u for u in report.unplaced if ":" in u]
    assert vias_in_pads(load_pcb(pcb))


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_fixvias_keeps_an_in_pad_via_it_cannot_move_on_a_declared_board(tmp_path):
    """On a board declared for via-in-pad, a GND via in its own pad with no
    clear spot nearby stays; fixvias used to delete it as a stuck plane
    via, reopening the join a person had made by hand."""
    import subprocess

    from kforge.board import fixvias, kicad_python
    from kforge.model.vias import vias_in_pads

    pcb = _small_4layer(tmp_path)
    _declare_via_in_pad(pcb, tmp_path)
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "fp = b.FindFootprintByReference('C1')\n"
        "pad = [p for p in fp.Pads() if p.GetNetname() == 'GND'][0]\n"
        "v = pcbnew.PCB_VIA(b); v.SetPosition(pad.GetPosition()); v.SetDrill(300000)\n"
        "v.SetWidth(600000); v.SetNet(pad.GetNet()); b.Add(v)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    report = fixvias(pcb, search_mm=0.0, plane_nets=["GND"])  # no spot to try
    assert report.unplaced == []
    assert vias_in_pads(load_pcb(pcb))


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_fixvias_leaves_a_microvia_alone(tmp_path):
    """A laser microvia in its own pad is the HDI design, not a router's
    mistake: fixvias sized every via to the net class's through via and
    moved it out of the pad, which on ICARUS Rev A would have grown all 317
    cathode microvias to 0.45/0.15 and pulled them off their LEDs."""
    import subprocess

    from kforge.board import fixvias, kicad_python

    pcb = _small_4layer(tmp_path)
    _declare_via_in_pad(pcb, tmp_path)
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "fp = b.FindFootprintByReference('C1')\n"
        "pad = [p for p in fp.Pads() if p.GetNetname() == 'GND'][0]\n"
        "v = pcbnew.PCB_VIA(b); v.SetViaType(pcbnew.VIATYPE_MICROVIA)\n"
        "v.SetLayerPair(pcbnew.F_Cu, pcbnew.In1_Cu)\n"
        "v.SetPosition(pad.GetPosition()); v.SetDrill(100000)\n"
        "v.SetWidth(300000); v.SetNet(pad.GetNet()); b.Add(v)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "print(pad.GetPosition().x, pad.GetPosition().y, flush=True)\n"
        "os._exit(0)\n"
    )
    out = subprocess.run(
        [kicad_python(), str(script)], check=True, capture_output=True, text=True
    ).stdout
    x, y = (int(v) for v in out.split()[-2:])
    fixvias(pcb, plane_nets=["GND"])
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "for v in b.GetTracks():\n"
        "    if v.GetClass() == 'PCB_VIA' and v.GetViaType() == pcbnew.VIATYPE_MICROVIA:\n"
        "        p = v.GetPosition()\n"
        "        print(p.x, p.y, v.GetWidth(pcbnew.F_Cu), v.GetDrillValue(), flush=True)\n"
        "os._exit(0)\n"
    )
    out = subprocess.run(
        [kicad_python(), str(probe)], check=True, capture_output=True, text=True
    ).stdout.split()
    assert out[-4:] == [str(x), str(y), "300000", "100000"]


def _freerouting() -> Path:
    from kforge.board import freerouting_jar

    return freerouting_jar()


FREEROUTING = _freerouting()


def _java_major() -> int:
    from kforge.board import _java, java_major

    return java_major(_java()) or 0


_FID = (
    '(comp (ref "FID1")\n\t\t\t(value "Fiducial")\n'
    '\t\t\t(footprint "Fiducial:Fiducial_1mm_Mask2mm")\n'
    '\t\t\t(libsource (lib "Mechanical") (part "Fiducial"))\n'
    '\t\t\t(property (name "exclude_from_bom"))\n'
    '\t\t\t(sheetpath (names "/") (tstamps "/")))\n\t\t'
)


@pytest.mark.kicad
def test_a_part_out_of_the_bom_is_out_of_the_position_files_too(tmp_path):
    """KiCad's fiducial footprint excludes itself from the BOM only. Sync
    left it in the position files, a state PCB-CPL refuses: a part nobody
    buys cannot be placed. The same goes for a part the netlist excludes."""
    text = SMALL.read_text().replace('(comp (ref "J1")', _FID + '(comp (ref "J1")', 1)
    text = text.replace(_R3, _R3 + '\n\t\t\t(property (name "exclude_from_bom"))')
    net, pcb = tmp_path / "small.net", tmp_path / "small.kicad_pcb"
    net.write_text(text)
    sync(net, pcb)
    parts = load_pcb(pcb).parts
    assert (parts["FID1"].in_bom, parts["FID1"].exclude_from_pos) == (False, True)
    assert (parts["R3"].in_bom, parts["R3"].exclude_from_pos) == (False, True)
    assert (parts["R2"].in_bom, parts["R2"].exclude_from_pos) == (True, False)


@pytest.mark.kicad
def test_the_router_is_told_of_a_pad_with_a_clearance_of_its_own(tmp_path):
    """KiCad's fiducial pad asks for 0.6 mm of bare board around it, and its
    Specctra export says nothing of it: Freerouting ran two tracks 0.4 mm
    from a fiducial. A pad with no net and a clearance of its own goes to
    the router as a keepout of the pad grown by that clearance."""
    from kforge.board.router import keep_clear_pads

    net, pcb = tmp_path / "small.net", tmp_path / "small.kicad_pcb"
    net.write_text(
        SMALL.read_text().replace('(comp (ref "J1")', _FID + '(comp (ref "J1")', 1)
    )
    sync(net, pcb, outline=OUTLINE, placements={"FID1": (20.0, 10.0, 0.0, "F")})
    (pad,) = keep_clear_pads(load_pcb(pcb))
    assert pad["layers"] == ["F.Cu"]
    assert pad["diameter_um"] == 1000 + 2 * 600  # the pad, and 0.6 mm round it
    fid = load_pcb(pcb).parts["FID1"]
    assert (pad["x_um"], pad["y_um"]) == (
        round(fid.x_mm * 1000),
        round(-fid.y_mm * 1000),
    )


def test_dsn_keeps_the_router_clear_of_such_pads():
    from kforge.board import _keep_clear

    dsn = "(pcb x\n  (structure\n    (layer F.Cu\n      (type signal))\n  )\n)\n"
    pads = [{"layers": ["F.Cu"], "x_um": 38500, "y_um": -29000, "diameter_um": 2200}]
    out = _keep_clear(dsn, pads)
    assert '(keepout "" (circle F.Cu 2200 38500 -29000))' in out
    assert out.index("(layer F.Cu") < out.index("(keepout") < out.rindex(")\n)")
    assert _keep_clear(dsn, []) == dsn


ROUTER_DSN = FIX / "kicad11"  # router.kicad_pcb exported by KiCad 10 and 11 (mkdsn.py)


def _keepouts_and_planes(dsn: str) -> tuple[list[str], list[tuple]]:
    flat = " ".join(dsn.split())
    keepouts = re.findall(r'\((?:wire_)?keepout "" \(polygon [^()]*\)\)', flat)
    planes = sorted(
        (name, layer, frozenset(zip(pts.split()[::2], pts.split()[1::2])))
        for name, layer, pts in re.findall(
            r"\(plane (\S+) \(polygon (\S+) 0 ([^()]*)\)\)", flat
        )
    )
    return keepouts, planes


def test_kicad_11s_router_input_is_given_as_kicad_10_writes_it():
    """KiCad 11's Specctra export keeps copper off the board edge with a
    keep-out along each edge, and gives the router each zone as protected
    wiring, not a plane. Freerouting routed the example board differently
    from KiCad 10's input either way; with both put as KiCad 10 writes them
    it routed it exactly as on KiCad 10."""
    from kforge.board import _as_kicad_10_exports

    k10 = (ROUTER_DSN / "router-10.dsn").read_text()
    k11 = (ROUTER_DSN / "router-11.dsn").read_text()
    out = _as_kicad_10_exports(k11, edge_clearance_mm=0.5)
    keepouts, planes = _keepouts_and_planes(out)
    # The outline's cutout and the rule area stay; the edge keep-outs go.
    assert (keepouts, planes) == _keepouts_and_planes(k10)
    assert len(keepouts) == 2 and len(planes) == 2
    assert "(wire (polygon" not in out
    assert out.index("(boundary") < out.index("(plane") < out.index("(keepout")


def test_kicad_10s_router_input_is_left_as_it_is():
    from kforge.board import _as_kicad_10_exports

    k10 = (ROUTER_DSN / "router-10.dsn").read_text()
    assert _as_kicad_10_exports(k10, edge_clearance_mm=0.5) == k10


def test_kicad_11_writes_no_edge_keep_outs_for_no_edge_clearance():
    """KiCad 11 adds them only for a clearance over 0.01 mm: without one,
    the keep-outs after the outline are its cutouts, and they stay."""
    from kforge.board import _as_kicad_10_exports

    k11 = (ROUTER_DSN / "router-11.dsn").read_text()
    given = _as_kicad_10_exports(k11, edge_clearance_mm=0.5)
    assert _as_kicad_10_exports(given, edge_clearance_mm=0.0) == given


def test_edge_keep_outs_that_do_not_add_up_are_refused():
    from kforge.board import _as_kicad_10_exports

    k11 = (ROUTER_DSN / "router-11.dsn").read_text()
    last = k11.rindex('(keepout "" (polygon signal')
    short = k11[:last] + k11[k11.index("(wire_keepout", last) :]
    with pytest.raises(ForgeError, match="router's input"):
        _as_kicad_10_exports(short, edge_clearance_mm=0.5)


def _router_tokens(dsn: str) -> list[str]:
    """The router's input as Freerouting reads it: its tokens, without the
    file's own name and the exporter's version."""
    dsn = re.sub(r"\(pcb [^\n]*\n", "", dsn, count=1)
    dsn = re.sub(r'\(host_version "[^"]*"\)', "", dsn)
    return re.findall(r'"[^"\n]*"|[()]|[^\s()]+', dsn)


def test_kicad_11s_routing_and_zones_reach_the_router_as_kicad_10_writes_them():
    """KiCad 11's export gives the router a board's existing routing in
    another form than 10's: each track and via as protected wiring, which
    Freerouting may not move (10 writes route, which it may), each track as
    a wire of its own (10 joins a run of them into one path), every number
    to 10 significant figures (10: 6), and a zone with a hole as one
    outline with a zero-width cut to it (10: the outline and a window).
    The router routed the same board differently on the two. Put as 10
    writes it, 11's input is 10's, down to a locked track 10 hands over as
    route because it carries on from an unlocked one."""
    from kforge.board import _as_kicad_10_exports

    k10 = (ROUTER_DSN / "wiring-10.dsn").read_text()
    k11 = (ROUTER_DSN / "wiring-11.dsn").read_text()
    zones = load_pcb(ROUTER_DSN / "wiring.kicad_pcb").zone_outlines
    out = _as_kicad_10_exports(k11, edge_clearance_mm=0.5, zones=zones)
    assert _router_tokens(out) == _router_tokens(k10)
    assert _as_kicad_10_exports(k10, edge_clearance_mm=0.5, zones=zones) == k10


def test_a_locked_track_reaches_the_router_fixed_even_carrying_on_from_an_unlocked_one():
    """KiCad 10's export joins a run of tracks into one path of the kind of
    its first track, so a locked track carrying on from an unlocked one went
    to the router as route, and Freerouting could move it. In the fixture
    the SIG track 9 -> 11 mm is locked and carries on from the unlocked
    7.5 -> 9 mm one. On either KiCad's export the locked track goes to the
    router as a fixed path of its own, the unlocked one stays route."""
    from kforge.board import _router_input
    from kforge.board.edits import routed_items

    board = ROUTER_DSN / "wiring.kicad_pcb"
    design, order = load_pcb(board), routed_items(board)
    seen = []
    for name in ("wiring-10.dsn", "wiring-11.dsn"):
        out = _router_input((ROUTER_DSN / name).read_text(), design, 0.5, order)
        wires = [
            " ".join(w.split())
            for w in re.findall(r"\(wire \(path [^()]*\)[^\n]*", out)
        ]
        assert (
            "(wire (path F.Cu 400 9000 -8234.56 11000 -9500)(net SIG)(type fix))"
            in wires
        )
        assert (
            "(wire (path F.Cu 400 7500 -8234.56 9000 -8234.56)(net SIG)(type route))"
            in wires
        )
        assert not any("7500 -8234.56 9000 -8234.56 11000" in w for w in wires)
        seen.append(_router_tokens(out))
    assert seen[0] == seen[1]


def test_kicad_11s_routing_reaches_the_router_in_the_boards_own_order():
    """KiCad 11 saves a track it was asked over its API to lock in another
    place among the board's tracks than KiCad 10 does, so `route --net`
    exported them in another order on 11; Freerouting, given the same
    wiring in another order, routed the example's SDA and SCL another way.
    The wiring goes to the router in the order the board had them."""
    from kforge.board import _as_kicad_10_exports
    from kforge.board.edits import routed_items

    k10 = (ROUTER_DSN / "wiring-10.dsn").read_text()
    k11 = (ROUTER_DSN / "wiring-11.dsn").read_text()
    lines = k11.split("\n")
    after = lines.index("  (wiring")
    wiring = [i for i, ln in enumerate(lines) if ln.startswith("    (wire (path")]
    vias = [i for i, ln in enumerate(lines) if i > after and ln.startswith("    (via ")]
    for picked in (wiring, vias):
        moved = [lines[i] for i in picked][::-1]
        for i, ln in zip(picked, moved):
            lines[i] = ln
    shuffled = "\n".join(lines)
    assert shuffled != k11
    board = ROUTER_DSN / "wiring.kicad_pcb"
    out = _as_kicad_10_exports(
        shuffled, 0.5, load_pcb(board).zone_outlines, routed_items(board)
    )
    assert _router_tokens(out) == _router_tokens(k10)


def test_dsn_holds_the_edge_clearance_off_the_outline_and_its_cutouts():
    """Freerouting keeps its own 0.5 mm from the outline (its default
    copper_to_edge_clearance_um) and only the default clearance from a
    cutout, whatever the board asks: on the example with 1.0 mm asked for,
    it ran four tracks 0.75 to 0.98 mm from the edge. The router is now
    given the board's clearance as a class on the outline and on each
    cutout, the same on KiCad 10's input and 11's."""
    from kforge.board import _as_kicad_10_exports, _edge_clearance

    for name in ("router-10.dsn", "router-11.dsn"):
        dsn = _as_kicad_10_exports((ROUTER_DSN / name).read_text(), 1.0)
        out = " ".join(_edge_clearance(dsn, 1.0).split())
        assert "(clearance 1000 (type kforgeedge_default))" in out
        boundary = out[out.index("(boundary") : out.index("(plane")]
        assert boundary.endswith("(clearance_class kforgeedge) ) ")
        (cutout,) = re.findall(
            r'\(keepout "" \(polygon signal [^()]*\)(?: \([^()]*\))*\)', out
        )
        assert cutout.endswith("(clearance_class kforgeedge))")
        # A rule area is not the edge: it keeps the clearance it had.
        (area,) = re.findall(r"\(wire_keepout [^\n]*?\)\)", out)
        assert "clearance_class" not in area


def test_dsn_edge_clearance_follows_the_board_even_below_freeroutings_own():
    """Freerouting's own 0.5 mm is too much for a board that asks 0.3 mm,
    and none at all must stay none: the class says exactly what the board
    says."""
    from kforge.board import _as_kicad_10_exports, _edge_clearance

    dsn = _as_kicad_10_exports((ROUTER_DSN / "router-10.dsn").read_text(), 0.5)
    assert "(clearance 300 (type kforgeedge_default))" in _edge_clearance(dsn, 0.3)
    assert "(clearance 0 (type kforgeedge_default))" in _edge_clearance(dsn, 0.0)
    assert "(clearance 125.5 (type" in _edge_clearance(dsn, 0.1255)


def test_route_names_the_pads_inside_the_edge_clearance():
    """A pad on a net whose copper lies within the edge clearance cannot be
    reached by the router, which keeps every trace that far from the edge
    (Freerouting 2.4.1 has no exception for a pad): on the example at
    2.0 mm, eight connections came back open. route names them, so they can
    be fanned out first."""
    from kforge.board.router import pads_inside_edge

    ex = Path(__file__).parent.parent / "examples" / "qwiic-power"
    design = load_pcb(ex / "qwiic-power.kicad_pcb")
    assert pads_inside_edge(design, 0.5) == []
    # J2's and J3's mounting pads are 0.725 mm from the edge, J1's shield
    # 0.81 mm (KiCad's DRC with 1.0 mm asked for); D1 is 1.155 mm away.
    at_1 = pads_inside_edge(design, 1.0)
    assert {p.split(":")[0] for p in at_1} == {"J1", "J2", "J3"}
    assert "J2:MP" in at_1 and "J3:MP" in at_1
    assert {"D1:1", "D1:2"} <= set(pads_inside_edge(design, 2.0))


@pytest.mark.kicad
@pytest.mark.skipif(
    not FREEROUTING.exists() or _java_major() < 25,
    reason="needs Freerouting 2.4 cached and Java 25 (KFORGE_JAVA)",
)
def test_route_keeps_tracks_the_boards_edge_clearance_from_the_edge(tmp_path):
    """The example with 1.0 mm asked from copper to the edge: Freerouting
    held only its own 0.5 mm and left four tracks 0.75 to 0.98 mm from it,
    each a copper_edge_clearance finding."""
    import json
    import shutil

    from kforge.board import route
    from kforge.kicad import drc_json

    ex = Path(__file__).parent.parent / "examples" / "qwiic-power"
    for suffix in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(ex / f"qwiic-power{suffix}", tmp_path / f"b{suffix}")
    pro = tmp_path / "b.kicad_pro"
    settings = json.loads(pro.read_text())
    settings["board"]["design_settings"]["rules"]["min_copper_edge_clearance"] = 1.0
    pro.write_text(json.dumps(settings, indent=2))
    pcb = tmp_path / "b.kicad_pcb"
    report = route(pcb, jar=FREEROUTING, passes=20, fresh=True)
    routed = [
        v["description"]
        for v in drc_json(pcb)["violations"]
        if v["type"] == "copper_edge_clearance"
        and any(
            i["description"].startswith(("Track", "Via", "Arc")) for i in v["items"]
        )
    ]
    assert routed == []
    assert {p.split(":")[0] for p in report.inside_edge} == {"J1", "J2", "J3"}


def test_freerouting_is_run_with_no_way_out_to_the_network():
    """Freerouting 2.4.1 sends usage data by default (allow_telemetry is
    true in its user profile) and checks GitHub for a newer release on
    every start. Its documented -da turns the first off; the second has
    no switch, so its HTTP client is pointed at a proxy on this machine
    that is not there."""
    from kforge.board import _freerouting_command

    cmd = _freerouting_command(
        "java", Path("fr.jar"), Path("b.dsn"), Path("b.ses"), passes=7
    )
    jar = cmd.index("-jar")
    assert cmd[:jar] == [
        "java",
        "-Dhttps.proxyHost=127.0.0.1",
        "-Dhttps.proxyPort=9",
        "-Dhttp.proxyHost=127.0.0.1",
        "-Dhttp.proxyPort=9",
    ]
    assert cmd[jar:] == [
        "-jar", "fr.jar", "-de", "b.dsn", "-do", "b.ses", "-mp", "7",
        "--gui.enabled=false", "-da",
    ]  # fmt: skip


@pytest.mark.kicad
def test_dsn_export_reports_each_pour_as_a_polygon_to_keep_clear(tmp_path):
    """A pour is copper the router cannot see as an obstacle: on dyad.ink Rev
    B main, Freerouting ran other nets across the VBAT pour on F.Cu and cut
    it in three (2026-12-12). The export reports each kforge:pour zone's
    outline on its layers, in the DSN's frame (um, y up), inset 0.6 mm: a
    keep-out over the whole pour also kept its own net off it, and the
    router left the charger's VBAT ball unjoined (dyad.ink, 2026-12-12).
    The open strip lets it bring the net onto the pour's edge."""
    from kforge.board.router import pour_outlines

    pcb = tmp_path / "small.kicad_pcb"
    sync(
        SMALL,
        pcb,
        outline=OUTLINE,
        layer_map={"OUTLINE": "Edge.Cuts"},
        pours=[
            {
                "net": "+5V",
                "layers": ["F.Cu"],
                "outline": [[2, 2], [12, 2], [12, 6], [2, 6]],
            }
        ],
    )
    (pour,) = pour_outlines(load_pcb(pcb))
    assert pour["layers"] == ["F.Cu"]
    xs = [x for x, _ in pour["points_um"]]
    ys = [y for _, y in pour["points_um"]]
    assert (max(xs) - min(xs), max(ys) - min(ys)) == (10000 - 1200, 4000 - 1200)


@pytest.mark.kicad
def test_dsn_export_keeps_every_piece_of_an_inset_pour(tmp_path):
    """A pour with a narrow neck comes apart when inset: each piece must
    reach the router, or one is left open to it."""
    from kforge.board.router import pour_outlines

    pcb = tmp_path / "small.kicad_pcb"
    # Two 4 mm squares joined by a 1.0 mm neck, which a 0.6 mm inset closes.
    dumbbell = [[2, 2], [6, 2], [6, 3.5], [10, 3.5], [10, 2], [14, 2], [14, 6],
                [10, 6], [10, 4.5], [6, 4.5], [6, 6], [2, 6]]  # fmt: skip
    sync(
        SMALL,
        pcb,
        outline=OUTLINE,
        layer_map={"OUTLINE": "Edge.Cuts"},
        pours=[{"net": "+5V", "layers": ["F.Cu"], "outline": dumbbell}],
    )
    pours = pour_outlines(load_pcb(pcb))
    assert len(pours) == 2
    xs = [x for p in pours for x, _ in p["points_um"]]
    assert max(xs) - min(xs) > 10000  # both squares


@pytest.mark.kicad
def test_dsn_export_for_named_nets_still_keeps_clear_of_pours(tmp_path, monkeypatch):
    """A route of a few nets drops the outer pours from its copy, and read
    their outlines after: the router got none, and on dyad.ink Rev B main
    cut a late net through the SYS and VBAT pours (2026-12-13)."""
    pcb = tmp_path / "small.kicad_pcb"
    square = [[2, 2], [8, 2], [8, 8], [2, 8]]
    sync(
        SMALL,
        pcb,
        outline=OUTLINE,
        layer_map={"OUTLINE": "Edge.Cuts"},
        pours=[{"net": "+5V", "layers": ["F.Cu"], "outline": square}],
    )
    dsn = _router_input(tmp_path, pcb, monkeypatch, nets=["GND"])
    assert "(plane +5V" not in dsn  # the pour itself is out of the copy
    assert dsn.count('(keepout "" (polygon F.Cu') == 1


def test_dsn_keeps_the_router_off_each_pour():
    from kforge.board import _keep_clear

    dsn = "(pcb x\n  (structure\n    (layer F.Cu\n      (type signal))\n  )\n)\n"
    pours = [{"layers": ["F.Cu"], "points_um": [[0, 0], [10000, 0], [10000, -4000]]}]
    out = _keep_clear(dsn, [], pours)
    assert '(keepout "" (polygon F.Cu 0 0 0 10000 0 10000 -4000 0 0))' in out
    assert out.index("(layer F.Cu") < out.index("(keepout") < out.rindex(")\n)")


def test_dsn_gives_a_netted_pad_its_own_clearance():
    """A pad on a net cannot be kept clear of, the router has to reach it.
    Freerouting takes a clearance class per pin instead: one class for
    each clearance asked for, defined as a net class with no nets."""
    from kforge.board import _pin_clearances

    dsn = (
        "(pcb x\n  (placement\n    (component R_0603\n"
        "      (place R1 28800 -26640 front 90 (PN 5.1k))\n"
        '      (place "R 2" 1 2 back 0 (PN "a (b)"))\n'
        "    )\n  )\n  (network\n    (net GND)\n"
        "    (class kicad_default GND\n      (rule (clearance 200))\n    )\n  )\n)\n"
    )
    pins = [
        {"ref": "R1", "pin": "2", "clearance_um": 600},
        {"ref": "R 2", "pin": "A 1", "clearance_um": 600},
        {"ref": "R1", "pin": "1", "clearance_um": 800},
    ]
    out = _pin_clearances(dsn, pins)
    assert (
        "(place R1 28800 -26640 front 90 (PN 5.1k) "
        "(pin 2 (clearance_class kforge600)) (pin 1 (clearance_class kforge800)))"
    ) in out
    assert (
        '(place "R 2" 1 2 back 0 (PN "a (b)") (pin "A 1" (clearance_class kforge600)))'
        in out
    )
    assert out.count("(class kforge600 (rule (clearance 600)))") == 1
    assert out.count("(class kforge800 (rule (clearance 800)))") == 1
    assert out.index("(class kforge600") < out.index("(class kicad_default")
    assert _pin_clearances(dsn, []) == dsn


def test_dsn_refuses_a_pin_it_cannot_place():
    from kforge import ForgeError
    from kforge.board import _pin_clearances

    with pytest.raises(ForgeError, match="R9"):
        _pin_clearances(
            "(pcb x\n  (placement\n  )\n  (network\n    (class a\n    )\n  )\n)\n",
            [{"ref": "R9", "pin": "1", "clearance_um": 600}],
        )


@pytest.mark.kicad
@pytest.mark.skipif(
    not FREEROUTING.exists() or _java_major() < 25,
    reason="needs Freerouting 2.4 cached and Java 25 (KFORGE_JAVA)",
)
def test_the_router_keeps_its_distance_from_a_netted_pad_that_asks_for_more(tmp_path):
    """The example board with 0.6 mm asked for round R1's ground pad: the
    router ran a VBUS track 0.235 mm from it, because KiCad's export drops
    a pad's own clearance."""
    import shutil

    from kforge.board import route
    from kforge.kicad import drc_json

    ex = Path(__file__).parent.parent / "examples" / "qwiic-power"
    for suffix in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(ex / f"qwiic-power{suffix}", tmp_path / f"b{suffix}")
    pcb = tmp_path / "b.kicad_pcb"
    text = pcb.read_text()
    at = text.index('(property "Reference" "R1"')
    pad = text.index('(pad "2"', at)
    net = text.index('(net "GND")', pad) + len('(net "GND")')
    pcb.write_text(text[:net] + "\n\t\t\t(clearance 0.6)" + text[net:])

    from kforge.board.router import own_clearance_pins

    assert own_clearance_pins(load_pcb(pcb)) == [
        {"ref": "R1", "pin": "2", "clearance_um": 600}
    ]
    route(pcb, jar=FREEROUTING, passes=20, fresh=True)
    near = [
        v["description"]
        for v in drc_json(pcb)["violations"]
        if v["type"] == "clearance"
        and any("of R1" in i["description"] for i in v["items"])
    ]
    assert near == []


@pytest.mark.kicad
@pytest.mark.skipif(
    not FREEROUTING.exists() or _java_major() < 25,
    reason="needs Freerouting 2.4 cached and Java 25 (KFORGE_JAVA)",
)
def test_route_leaves_nothing_unconnected(tmp_path):
    from kforge.board import route
    from kforge.kicad import drc_json

    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (15.0, 25.0, 0.0, "F"),
        "R3": (30.0, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE, placements=placements)
    report = route(pcb, jar=FREEROUTING, passes=10)
    assert report.tracks > 0
    drc = drc_json(pcb)
    assert drc.get("unconnected_items", []) == []
    # A placement change: fresh drops the old wires rather than keeping them.
    sync(SMALL, pcb, placements={"R3": (25.0, 22.0, 90.0, "F")})
    again = route(pcb, jar=FREEROUTING, passes=10, fresh=True)
    assert again.tracks > 0
    assert drc_json(pcb).get("unconnected_items", []) == []


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_joins_every_pad_of_a_plane_net_to_its_plane(tmp_path):
    """Nothing routed, GND poured on In1: every GND pad is left unconnected
    until stitch fans each one out to a via on the plane."""
    from kforge.board import stitch
    from kforge.kicad import drc_json

    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (15.0, 25.0, 0.0, "F"),
        "R3": (30.0, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(
        SMALL, pcb, outline=OUTLINE, placements=placements, copper_layers=4,
        zones={"GND": "In1.Cu"}, power_layers=["In1.Cu"],
    )  # fmt: skip

    def open_on(net):
        return [
            v for v in drc_json(pcb).get("unconnected_items", [])
            if any(f"[{net}]" in i["description"] for i in v["items"])
        ]  # fmt: skip

    assert open_on("GND")
    report = stitch(pcb, ["GND"])
    assert report.vias > 0
    assert open_on("GND") == []
    assert [
        v
        for v in drc_json(pcb)["violations"]
        if v["type"] in ("clearance", "shorting_items")
    ] == []


SPACING = (
    "clearance",
    "hole_clearance",
    "hole_to_hole",
    "shorting_items",
    "connection_width",
)


def _small_4layer(tmp_path):
    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (15.0, 25.0, 0.0, "F"),
        "R3": (30.0, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(
        SMALL, pcb, outline=OUTLINE, placements=placements, copper_layers=4,
        zones={"GND": "In1.Cu"}, power_layers=["In1.Cu"],
    )  # fmt: skip
    return pcb


@pytest.mark.kicad
def test_fanout_gives_each_pad_a_locked_stub_and_via_and_unroute_keeps_them(tmp_path):
    """Fanout is the step a person does before routing a tight part: a short
    thin stub off each pad, ending in a via. The stubs are locked so the
    router keeps them, and unroute clears everything else."""
    from kforge.board import fanout, unroute
    from kforge.kicad import drc_json

    pcb = _small_4layer(tmp_path)
    report = fanout(pcb, ["R1", "R2"], width_mm=0.2, length_mm=0.4, via=True)
    assert report.vias == 4 and report.unplaced == []
    text = pcb.read_text()
    assert text.count("(locked yes)") >= 8  # 4 stubs + 4 vias
    assert [v for v in drc_json(pcb)["violations"] if v["type"] in SPACING] == []

    # A second pass skips pads that already have their stub.
    assert fanout(pcb, ["R1", "R2"], via=False).tracks == 0
    left = unroute(pcb)
    assert left.vias == 4 and left.tracks == 4  # the locked fanout stays
    assert unroute(pcb, everything=True).tracks == 0


@pytest.mark.kicad
def test_fanout_names_what_blocks_a_pad_it_cannot_fan_out(tmp_path):
    """dyad.ink Rev B main, 2026-12-12: fanout said 'not placed: J1:A6' at
    every length, and the cause, a resistor's pad in the stubs' way, took a
    hunt to find. A pad it cannot fan out now names what stopped it."""
    from kforge.board import fanout

    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (12.5, 25.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (15.0, 15.0, 0.0, "F"),
        "R3": (30.0, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(
        SMALL, pcb, outline=OUTLINE, placements=placements, copper_layers=4,
        zones={"GND": "In1.Cu"}, power_layers=["In1.Cu"],
    )  # fmt: skip
    report = fanout(pcb, ["R1"], width_mm=0.2, length_mm=1.0, via=True)
    assert report.unplaced == ["R1:2 (blocked by U1:1)"]


_PASTE_ONLY = """(kicad_pcb (version 20260206) (generator "pcbnew")
  (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (13 "F.Paste" user) (1 "F.Mask" user)
    (25 "Edge.Cuts" user))
  (net 0 "") (net 1 "VBUS") (net 2 "GND")
  (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1) (type solid)) (fill no)
    (layer "Edge.Cuts") (uuid "e0000000-0000-4000-8000-000000000000"))
  (footprint "R_0402" (layer "F.Cu") (at 10 10)
    (uuid "f1000000-0000-4000-8000-000000000000")
    (property "Reference" "R1" (at 0 -1) (layer "F.SilkS")
      (uuid "f1100000-0000-4000-8000-000000000000"))
    (pad "1" smd rect (at -0.5 0) (size 0.3 0.3) (layers "F.Cu" "F.Paste" "F.Mask")
      (net 2 "GND") (uuid "f1200000-0000-4000-8000-000000000000"))
    (pad "2" smd rect (at 0.5 0) (size 0.3 0.3) (layers "F.Cu" "F.Paste" "F.Mask")
      (net 1 "VBUS") (uuid "f1300000-0000-4000-8000-000000000000")))
  (footprint "Paste" (layer "F.Cu") (at 8.95 10)
    (uuid "f2000000-0000-4000-8000-000000000000")
    (property "Reference" "P1" (at 0 -1) (layer "F.SilkS")
      (uuid "f2100000-0000-4000-8000-000000000000"))
    (pad "" smd rect (at 0 0) (size 0.2 0.2) (layers "F.Paste")
      (uuid "f2200000-0000-4000-8000-000000000000"))))
"""


@pytest.mark.kicad
def test_fanout_takes_a_pad_with_no_copper_as_no_copper(tmp_path):
    """A pad on F.Paste alone (a paste window, a fiducial's mask opening)
    is no copper, and a via may sit on it: fanout held every via's ring
    off it as if it were an SMD pad, and sent R1:1's via off at 45 degrees
    where straight out was clear."""
    import json

    from kforge.board import fanout
    from kforge.model.from_pcb import load_pcb

    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text(_PASTE_ONLY)
    pcb.with_suffix(".kicad_pro").write_text(
        json.dumps(
            {"net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]}}
        )
    )
    report = fanout(pcb, ["R1"], nets=["GND"], width_mm=0.2, length_mm=0.4,
                    via_pad_mm=0.4, via_drill_mm=0.2)  # fmt: skip
    assert report.vias == 1 and report.unplaced == []
    (via,) = load_pcb(pcb).vias
    # Straight out of the pad: its centre 9.5, half its 0.3 mm, then 0.4 mm.
    assert (via.x_mm, via.y_mm) == (8.95, 10.0)


def _via_sizes(pcb) -> dict[str, set[tuple[float, float]]]:
    """Every via's (pad, drill) in mm, by net name."""
    import re

    text = pcb.read_text()
    sizes: dict[str, set[tuple[float, float]]] = {}
    for body in re.findall(r"\(via\b.*?\n\t\)", text, flags=re.DOTALL):
        net = must(re.search(r'\(net "?([^")]+)"?\)', body)).group(1)
        size = float(must(re.search(r"\(size ([\d.]+)\)", body)).group(1))
        drill = float(must(re.search(r"\(drill ([\d.]+)\)", body)).group(1))
        sizes.setdefault(net, set()).add((size, drill))
    return sizes


@pytest.mark.kicad
def test_fanout_vias_are_their_net_class_s_size(tmp_path):
    """Fanout's fixed 0.40/0.20 via came out under a board's 0.45 mm
    minimum (MRBP v3, 2026-10-15), as stitch's once did. Each via is its
    own net's class via: a power net's larger one does not size the rest."""
    import json

    from kforge.board import fanout

    pcb = _small_4layer(tmp_path)
    pro = pcb.with_suffix(".kicad_pro")
    project = json.loads(pro.read_text()) if pro.exists() else {}
    project["net_settings"] = {
        "classes": [
            {"name": "Default", "via_diameter": 0.5, "via_drill": 0.25},
            {"name": "Power", "via_diameter": 0.7, "via_drill": 0.35},
        ],
        "netclass_patterns": [{"netclass": "Power", "pattern": "+5V"}],
    }
    pro.write_text(json.dumps(project))

    report = fanout(pcb, ["R1", "R2"], via=True)
    assert report.vias == 4 and report.unplaced == []
    sizes = _via_sizes(pcb)
    assert sizes.pop("+5V") == {(0.7, 0.35)}
    assert sizes and all(found == {(0.5, 0.25)} for found in sizes.values()), sizes


@pytest.mark.kicad
def test_fanout_takes_a_via_size_when_given_one(tmp_path):
    from kforge.board import fanout

    pcb = _small_4layer(tmp_path)
    fanout(pcb, ["R1"], via=True, via_pad_mm=0.6, via_drill_mm=0.3)
    assert set().union(*_via_sizes(pcb).values()) == {(0.6, 0.3)}


def _gnd_land(pcb, ref):
    (land,) = [x for x in load_pcb(pcb).parts[ref].lands if x.net == "GND"]
    return land


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_pad_target_drops_a_via_beside_a_named_pad(tmp_path):
    """dyad.ink (2026-10-03): a converter's ground pads reached the plane
    through 3 to 19 mm of pour because nothing was stranded, so stitch never
    looked at them. A named pad gets its own via beside it, joined by a
    short track, and a second run adds nothing."""
    import math

    from kforge.board import stitch
    from kforge.kicad import drc_json
    from kforge.model.vias import absolute_pad_center, vias_in_pads

    pcb = _small_4layer(tmp_path)
    stitch(pcb, ["GND"])
    land = _gnd_land(pcb, "C1")
    target = f"C1:{land.number}"
    design = load_pcb(pcb)
    cx, cy = absolute_pad_center(design.parts["C1"], land)
    reach = 1.0 + max(land.size_x_mm, land.size_y_mm)

    def near(d):
        return [v for v in d.vias if math.hypot(v.x_mm - cx, v.y_mm - cy) <= reach]

    had = len(near(design))
    report = stitch(pcb, ["GND"], pads=[target], have_mm=0.0)
    assert report.unplaced == [] and report.vias == 1
    after = load_pcb(pcb)
    assert len(near(after)) == had + 1
    assert vias_in_pads(after) == ()
    assert [v for v in drc_json(pcb)["violations"] if v["type"] in SPACING] == []
    again = stitch(pcb, ["GND"], pads=[target])
    assert again.vias == 0 and again.unplaced == []


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_keeps_another_nets_copper_out_of_a_pour(tmp_path):
    """dyad.ink Rev B main (2026-12-12): stitch joined C4's ground pad to a
    via by a track straight across the VBAT pour on F.Cu and cut it in two.
    A pour is copper too: another net's via or track stays out of it."""

    from kforge.board import stitch
    from kforge.model.vias import absolute_pad_center

    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (15.0, 25.0, 0.0, "F"),
        "R3": (30.0, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    pour = [[6.0, 1.0], [14.0, 1.0], [14.0, 9.0], [6.0, 9.0]]  # round C1
    sync(
        SMALL, pcb, outline=OUTLINE, placements=placements, copper_layers=4,
        zones={"GND": "In1.Cu"}, power_layers=["In1.Cu"],
        pours=[{"net": "+5V", "layers": ["F.Cu"], "outline": pour}],
    )  # fmt: skip
    land = _gnd_land(pcb, "C1")
    design = load_pcb(pcb)
    cx, cy = absolute_pad_center(design.parts["C1"], land)
    before = {(v.x_mm, v.y_mm) for v in design.vias}
    stitch(pcb, ["GND"], pads=[f"C1:{land.number}"], have_mm=0.0, search_mm=8.0)
    new = [v for v in load_pcb(pcb).vias if (v.x_mm, v.y_mm) not in before]
    # C1 sits 4 mm inside the pour on every side; a via of GND must not.
    assert all(abs(v.x_mm - cx) > 3.7 or abs(v.y_mm - cy) > 3.7 for v in new), new


def _small_with_pour(tmp_path, layers, outline):
    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (15.0, 25.0, 0.0, "F"),
        "R3": (30.0, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(
        SMALL, pcb, outline=OUTLINE, placements=placements, copper_layers=4,
        zones={"GND": "In1.Cu"}, power_layers=["In1.Cu"],
        pours=[{"net": "+5V", "layers": layers, "outline": outline}],
    )  # fmt: skip
    return pcb


@pytest.mark.kicad
def test_fanout_to_pour_joins_a_pad_to_its_pour_on_another_layer(tmp_path):
    """dyad.ink Rev B (2026-12-13): the router joined a charger's 0.4 mm
    ball to its B.Cu SYS pour in some runs and not others. fanout --to-pour
    draws the link itself: a locked stub from the pad and a via inside its
    own net's pour, on the pour's layer."""
    from kforge.board import fanout
    from kforge.model.zones import on_copper

    pcb = _small_with_pour(
        tmp_path, ["B.Cu"], [[17.0, 3.0], [21.0, 3.0], [21.0, 7.0], [17.0, 7.0]]
    )
    report = fanout(pcb, ["C2"], nets=["+5V"], to_pour=True, reach_mm=6.0, width_mm=0.3)
    assert report.unplaced == [] and report.vias == 1 and report.tracks >= 1
    design = load_pcb(pcb)
    (via,) = [v for v in design.vias if v.net == "+5V"]
    assert on_copper(design, "B.Cu", via.x_mm, via.y_mm, "+5V")


@pytest.mark.kicad
def test_fanout_to_pour_on_the_pads_own_layer_needs_no_via(tmp_path):
    from kforge.board import fanout

    pcb = _small_with_pour(
        tmp_path, ["F.Cu"], [[17.0, 3.0], [21.0, 3.0], [21.0, 7.0], [17.0, 7.0]]
    )
    report = fanout(pcb, ["C2"], nets=["+5V"], to_pour=True, reach_mm=6.0, width_mm=0.3)
    assert report.unplaced == [] and report.vias == 0 and report.tracks >= 1


@pytest.mark.kicad
def test_fanout_to_pour_names_a_pad_it_cannot_reach(tmp_path):
    from kforge.board import fanout

    pcb = _small_with_pour(
        tmp_path, ["B.Cu"], [[30.0, 20.0], [34.0, 20.0], [34.0, 24.0], [30.0, 24.0]]
    )
    report = fanout(pcb, ["C2"], nets=["+5V"], to_pour=True, reach_mm=3.0)
    assert report.vias == 0 and [u.split(" ")[0] for u in report.unplaced] == ["C2:1"]
    assert "pour" in report.unplaced[0]


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_pad_target_drops_a_via_beside_every_pad_with_that_number(tmp_path):
    """A U.FL receptacle's two ground pads are both pad 2, either side of
    the centre pin (dyad.ink's antenna relay, 2026-10-06). A coplanar line
    wants the top ground tied to the plane beside each of them, not beside
    whichever pad KiCad lists first."""
    import math

    from kforge.board import stitch
    from kforge.kicad import drc_json
    from kforge.model.vias import absolute_pad_center

    pcb = tmp_path / "coax.kicad_pcb"
    sync(
        FIX / "board" / "coax.net", pcb, outline=OUTLINE, copper_layers=2,
        placements={"J1": (15.0, 20.0, 180.0, "F"), "J2": (25.0, 20.0, 0.0, "F")},
        zones={"GND": "F.Cu,B.Cu"},
    )  # fmt: skip
    report = stitch(pcb, ["GND"], pads=["J1:2"], have_mm=0.0)
    assert report.unplaced == [] and report.vias == 2
    design = load_pcb(pcb)
    grounds = [
        absolute_pad_center(design.parts["J1"], land)
        for land in design.parts["J1"].lands
        if land.number == "2"
    ]
    assert len(grounds) == 2
    for gx, gy in grounds:
        assert any(math.hypot(v.x_mm - gx, v.y_mm - gy) <= 2.5 for v in design.vias)
    assert [v for v in drc_json(pcb)["violations"] if v["type"] in SPACING] == []


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_in_pad_puts_a_via_at_the_pad_centre_only_on_a_declared_board(tmp_path):
    """Espressif's WROOM-1U land pattern (datasheet v1.8, fig. 11-2) draws
    thermal vias in the module's EPAD. in_pads drops one at the centre of
    every pad with that number, and only on a board built with plugged,
    capped vias; otherwise it refuses and says so."""
    from kforge.board import stitch
    from kforge.model.vias import vias_in_pads

    pcb = _small_4layer(tmp_path)
    target = f"C1:{_gnd_land(pcb, 'C1').number}"
    refused = stitch(pcb, ["GND"], in_pads=[target])
    assert any(u.startswith(target) for u in refused.unplaced)
    assert ("C1", target.split(":")[1]) not in vias_in_pads(load_pcb(pcb))

    declared = tmp_path / "declared"
    declared.mkdir()
    pcb = _small_4layer(declared)
    _declare_via_in_pad(pcb, tmp_path)
    report = stitch(pcb, ["GND"], in_pads=[target])
    assert not any(u.startswith(target) for u in report.unplaced)
    assert ("C1", target.split(":")[1]) in vias_in_pads(load_pcb(pcb))


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_never_leaves_a_spacing_violation(tmp_path):
    """Every via and track stitch adds is checked by KiCad's own DRC, and any
    one it flags is taken out again and reported, never left in."""
    from kforge.board import stitch
    from kforge.kicad import drc_json

    pcb = _small_4layer(tmp_path)
    stitch(pcb, ["GND"])
    assert [v for v in drc_json(pcb)["violations"] if v["type"] in SPACING] == []


@pytest.mark.kicad
def test_clean_removes_dangling_vias_even_locked_ones(tmp_path):
    """A fanout via the router never used dangles, and KiCad's own cleanup
    skips it because fanout locks it. clean takes it out and keeps the stub."""
    from kforge.board import clean, fanout
    from kforge.kicad import drc_json

    pcb = _small_4layer(tmp_path)
    added = fanout(pcb, ["R3"], via=True)
    assert added.vias >= 1

    def dangling():
        return [v for v in drc_json(pcb)["violations"] if v["type"] == "via_dangling"]

    assert dangling()
    report = clean(pcb)
    assert report.vias == added.vias
    assert dangling() == []
    assert pcb.read_text().count("(segment") == added.tracks  # the stubs stay


def _stitched_plane_board(tmp_path):
    """Four layers, GND poured on In1, every GND pad stitched to it."""
    from kforge.board import stitch

    pcb = _small_4layer(tmp_path)
    assert stitch(pcb, ["GND"]).vias > 0
    return pcb


def _open_gnd(pcb):
    from kforge.kicad import drc_json

    return [
        v for v in drc_json(pcb, refill=True).get("unconnected_items", [])
        if any("[GND]" in i["description"] for i in v["items"])
    ]  # fmt: skip


def _gnd_vias(pcb):
    """(x, y) in nm of every GND via, in file order."""
    import re

    return [
        (round(float(x) * 1e6), round(float(y) * 1e6))
        for x, y in re.findall(
            r'\(via\s+\(at ([-\d.]+) ([-\d.]+)\)(?:(?!\n\t\)).)*?\(net "GND"\)',
            pcb.read_text(),
            re.DOTALL,
        )
    ]


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_clean_keeps_a_via_that_is_a_pads_only_way_to_its_plane(tmp_path):
    """A stitch via was reported as dangling, clean took it out, and the pad
    it tied to the ground plane was left open while every command exited 0.
    Whatever DRC calls a via, clean does not remove one whose removal leaves
    more of the board unconnected than before, and it says which it kept."""
    from kforge.board import _remove

    pcb = _stitched_plane_board(tmp_path)
    assert _open_gnd(pcb) == []
    needed = _gnd_vias(pcb)
    assert needed

    # Hand clean's own remover every stitch via, as if DRC had named them.
    groups = [{"via": list(v), "track": None, "label": "dangling via"} for v in needed]
    report = _remove(pcb, groups, keep_ties=True)

    assert _open_gnd(pcb) == []
    assert sorted(_gnd_vias(pcb)) == sorted(needed)
    assert len(report["kept"]) == len(needed)


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_clean_judges_vias_on_freshly_filled_pours(tmp_path):
    """DRC reads the fills saved in the file. A pour drawn or changed since
    the last fill is not there for it, so a via into that pour looks tied on
    one layer only. clean has the pours filled before it asks."""
    import subprocess

    from kforge.board import clean, kicad_python

    pcb = _stitched_plane_board(tmp_path)
    x, y = _gnd_vias(pcb)[0]
    # Take the via's stub away and pour GND on the front over where it was:
    # the via is now the front pour's tie to the plane. Saved unfilled.
    script = tmp_path / "pour.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        f"at = pcbnew.VECTOR2I({x}, {y})\n"
        "for t in list(b.GetTracks()):\n"
        "    if t.GetClass() == 'PCB_TRACK' and (t.GetStart() == at or t.GetEnd() == at):\n"
        "        b.Delete(t)\n"
        "z = pcbnew.ZONE(b); z.SetLayer(pcbnew.F_Cu); z.SetNet(b.FindNet('GND'))\n"
        "o = z.Outline(); o.NewOutline(); M = pcbnew.FromMM\n"
        "for px, py in ((-3, -3), (3, -3), (3, 3), (-3, 3)):\n"
        "    o.Append(at.x + M(px), at.y + M(py))\n"
        "z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL); z.SetIsFilled(False)\n"
        "b.Add(z)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    before = _gnd_vias(pcb)

    report = clean(pcb)

    assert (x, y) in _gnd_vias(pcb), "the pour's tie to the plane was removed"
    assert sorted(_gnd_vias(pcb)) == sorted(before) and report.vias == 0


def test_dsn_forbids_vias_in_smd_pads():
    """KiCad's Specctra export leaves via_at_smd unset, and Freerouting then
    drops vias inside SMD pads: eight on dyad.ink's main board, which PCB-
    VIAPAD refused. The DSN handed to the router now says no."""
    from kforge.board import _no_vias_in_pads

    dsn = "(pcb x\\n  (structure\\n    (layer F.Cu\\n      (type signal))\\n  )\\n)\\n"
    out = _no_vias_in_pads(dsn)
    assert "(control (via_at_smd off))" in out
    assert out.index("(structure") < out.index("(control") < out.index("(layer F.Cu")
    assert _no_vias_in_pads(out).count("via_at_smd") == 1


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_fixvias_moves_a_via_out_of_its_pad_and_keeps_it_connected(tmp_path):
    """A router's via dropped inside an SMD pad is moved to the nearest spot
    whose hole clears every SMD pad, with a track from the pad to it; the
    board stays connected and PCB-VIAPAD finds nothing."""
    from kforge.board import fixvias
    from kforge.kicad import drc_json
    from kforge.model.vias import vias_in_pads

    pcb = _small_4layer(tmp_path)
    # Plant an undersized GND via at the centre of C1's GND pad, as a router
    # or a hand might.
    import subprocess

    from kforge.board import kicad_python

    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, sys, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "fp = b.FindFootprintByReference('C1')\n"
        "pad = [p for p in fp.Pads() if p.GetNetname() == 'GND'][0]\n"
        "for t in list(b.GetTracks()):\n"
        "    b.Delete(t)\n"
        "v = pcbnew.PCB_VIA(b); v.SetPosition(pad.GetPosition()); v.SetDrill(200000)\n"
        "v.SetWidth(300000); v.SetNet(pad.GetNet()); b.Add(v)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    assert vias_in_pads(load_pcb(pcb))

    report = fixvias(pcb)
    assert report.vias == 1 and report.unplaced == []
    assert vias_in_pads(load_pcb(pcb)) == ()
    drc = drc_json(pcb)
    assert [
        v
        for v in drc["violations"]
        if v["type"] in SPACING + ("via_diameter", "annular_width")
    ] == []
    # C1's GND pad still reaches the plane through the moved via. (The
    # fixture's other GND pads were never stitched, so GND as a whole is not
    # the test.)
    assert not any(
        "[GND] of C1" in i["description"]
        for v in drc.get("unconnected_items", [])
        for i in v["items"]
    )


@pytest.mark.kicad
def test_fixvias_carries_out_kforge_s_plan_and_drc_agrees(tmp_path):
    """tests/fixtures/board/fixvias.kicad_pcb: the qwiic example with a GND
    via planted in C1's GND pad and another shrunk. kforge decides both
    changes from the file; pcbnew only moves and grows the vias and adds
    the joining track, and KiCad's DRC finds no spacing problem after."""
    import shutil

    from kforge.board import fixvias
    from kforge.board.edits import SetVia
    from kforge.board.fixvias_plan import plan_fixvias
    from kforge.kicad import drc_json
    from kforge.model.vias import vias_in_pads
    from kforge.sexpr import parse_file

    example = Path(__file__).parent.parent / "examples" / "qwiic-power"
    pcb = tmp_path / "fixvias.kicad_pcb"
    shutil.copy(Path(__file__).parent / "fixtures/board/fixvias.kicad_pcb", pcb)
    for ext in ("kicad_pro", "kicad_dru"):
        shutil.copy(example / f"qwiic-power.{ext}", tmp_path / f"fixvias.{ext}")
    assert vias_in_pads(load_pcb(pcb))
    plan = plan_fixvias(pcb, [])
    report = fixvias(pcb)
    assert report.vias == 2 and report.unplaced == []
    got = {
        n.need("uuid").atom(): (
            tuple(round(float(v) * 1e6) for v in n.need("at").atoms()[:2]),
            round(float(n.need("size").atom()) * 1e6),
            round(float(n.need("drill").atom()) * 1e6),
        )
        for n in parse_file(pcb).all("via")
    }
    for e in plan.edits:
        if isinstance(e, SetVia):
            assert got[e.uuid] == (e.at, e.width, e.drill)
    assert vias_in_pads(load_pcb(pcb)) == ()
    assert [v for v in drc_json(pcb)["violations"] if v["type"] in SPACING] == []


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_fixvias_moves_a_via_whose_ring_laps_a_pad(tmp_path):
    """dyad.ink main, 2026-10-04: a via 0.196 mm off C8's pad had its hole
    clear and its ring on the pad, which a tented build cannot cover.
    fixvias moves it until the ring clears every SMD pad, and the pad
    stays joined to it."""
    import subprocess

    from kforge.board import fixvias, kicad_python
    from kforge.kicad import drc_json
    from kforge.model.vias import vias_in_pads, vias_touching_pads

    pcb = _small_4layer(tmp_path)
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "fp = b.FindFootprintByReference('C1')\n"
        "pad = [p for p in fp.Pads() if p.GetNetname() == 'GND'][0]\n"
        "for t in list(b.GetTracks()):\n"
        "    b.Delete(t)\n"
        "c = pad.GetPosition()\n"
        "edge = c.x + pad.GetBoundingBox().GetWidth() // 2\n"
        "v = pcbnew.PCB_VIA(b); v.SetPosition(pcbnew.VECTOR2I(edge + 196000, c.y))\n"
        "v.SetDrill(200000); v.SetWidth(400000); v.SetNet(pad.GetNet()); b.Add(v)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    design = load_pcb(pcb)
    assert vias_in_pads(design) == () and vias_touching_pads(design)

    report = fixvias(pcb)
    assert report.unplaced == []
    assert vias_touching_pads(load_pcb(pcb)) == ()
    drc = drc_json(pcb)
    assert [v for v in drc["violations"] if v["type"] in SPACING] == []
    assert not any(
        "[GND] of C1" in i["description"]
        for v in drc.get("unconnected_items", [])
        for i in v["items"]
    )


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_fixvias_keeps_the_board_s_own_hole_to_hole_minimum(tmp_path):
    """ICARUS a2-main, whose setup asks 0.28 mm between holes: the old
    fixvias kept a fixed 0.25 mm, so it moved a via out of U1's pad to a
    spot 0.2507 mm from another via's hole, and KiCad's DRC flagged it.
    Here a GND via sits in C1's GND pad, and a second GND via waits 0.26
    mm (hole to hole) from the spot the first would go to."""
    import json
    import shutil
    import subprocess

    from kforge.board import fixvias, kicad_python
    from kforge.kicad import drc_json
    from kforge.sexpr import parse_file

    pcb = _small_4layer(tmp_path)
    plant = (
        "import pcbnew, os, sys\n"
        "b = pcbnew.LoadBoard(sys.argv[1])\n"
        "pad = [p for p in b.FindFootprintByReference('C1').Pads()"
        " if p.GetNetname() == 'GND'][0]\n"
        "if len(sys.argv) == 2:\n"
        "    for t in list(b.GetTracks()):\n"
        "        b.Delete(t)\n"
        "    at = pad.GetPosition()\n"
        "    size = (200000, 400000)\n"
        "else:\n"
        "    at = pcbnew.VECTOR2I(int(sys.argv[2]), int(sys.argv[3]))\n"
        "    size = (int(sys.argv[4]), int(sys.argv[5]))\n"
        "v = pcbnew.PCB_VIA(b); v.SetPosition(at)\n"
        "v.SetDrill(size[0]); v.SetWidth(size[1]); v.SetNet(pad.GetNet()); b.Add(v)\n"
        "pcbnew.SaveBoard(sys.argv[1], b)\n"
        "os._exit(0)\n"
    )
    script = tmp_path / "plant.py"
    script.write_text(plant)
    subprocess.run(
        [kicad_python(), str(script), str(pcb)], check=True, capture_output=True
    )
    pro = pcb.with_suffix(".kicad_pro")
    settings = json.loads(pro.read_text())
    settings["board"]["design_settings"]["rules"]["min_hole_to_hole"] = 0.28
    pro.write_text(json.dumps(settings, indent=2))

    # Where the via goes with nothing else in the way.
    trial = tmp_path / "trial"
    trial.mkdir()
    for f in tmp_path.glob("small.kicad_*"):
        shutil.copy(f, trial / f.name)
    before = {n.need("uuid").atom() for n in parse_file(pcb).all("via")}
    fixvias(trial / "small.kicad_pcb")
    (moved,) = [
        n for n in parse_file(trial / "small.kicad_pcb").all("via")
        if n.need("uuid").atom() in before
    ]  # fmt: skip
    x, y = (round(float(v) * 1e6) for v in moved.need("at").atoms()[:2])
    drill = round(float(moved.need("drill").atom()) * 1e6)
    width = round(float(moved.need("size").atom()) * 1e6)
    # A second GND via of the same size straight below that spot, its hole
    # 0.26 mm away.
    below = y + drill + 260_000
    subprocess.run(
        [kicad_python(), str(script), str(pcb), str(x), str(below), str(drill), str(width)],
        check=True, capture_output=True,
    )  # fmt: skip

    report = fixvias(pcb)
    assert report.unplaced == []
    drc = drc_json(pcb)
    assert [v for v in drc["violations"] if v["type"] in SPACING] == []


@pytest.mark.kicad
@pytest.mark.icarus_corpus
def test_fixvias_never_joins_a_moved_via_across_another_net_s_pad(icarus, tmp_path):
    """ICARUS rev B: the old fixvias moved the GND via in a pad beside U4
    and joined it with a B.Cu track from where it was, not testing the
    track inside the pad's own span; the track crossed U4's VDD_NRF pad 40
    and KiCad's DRC found the two nets shorted. fixvias may leave the via
    where it is, but adds nothing DRC flags."""
    import shutil

    from kforge.board import fixvias
    from kforge.kicad import drc_json

    src = icarus / "rev-b/icarus"
    if not (src / "icarus.kicad_pcb").exists():
        pytest.skip(f"rev B not present at {src}")
    for ext in ("kicad_pcb", "kicad_pro", "kicad_dru"):
        if (src / f"icarus.{ext}").exists():
            shutil.copy(src / f"icarus.{ext}", tmp_path / f"icarus.{ext}")
    pcb = tmp_path / "icarus.kicad_pcb"

    def spacing():
        found = [v for v in drc_json(pcb)["violations"] if v["type"] in SPACING]
        return sorted(v["description"] for v in found)

    before = spacing()
    fixvias(pcb)
    assert spacing() == before


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_never_laps_a_via_ring_onto_a_pad(tmp_path):
    from kforge.board import stitch
    from kforge.model.vias import vias_touching_pads

    pcb = _small_4layer(tmp_path)
    stitch(pcb, ["GND"])
    assert vias_touching_pads(load_pcb(pcb)) == ()


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_never_puts_a_via_in_a_pad(tmp_path):
    from kforge.board import stitch
    from kforge.model.vias import vias_in_pads

    pcb = _small_4layer(tmp_path)
    stitch(pcb, ["GND"])
    assert vias_in_pads(load_pcb(pcb)) == ()


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_searches_the_whole_stranded_island(tmp_path):
    """DRC names one end of a stranded GND track. On dyad.ink's main board
    that end sat in J6's pad row, boxed in by the next pads, while the far end
    at J6's mounting tab had room for a via. Stitch reported no clear spot.
    Here the named end sits in a corridor of another net too narrow for a via;
    the other end, 4 mm away, is open board."""
    import subprocess

    from kforge.board import kicad_python, stitch
    from kforge.kicad import drc_json

    pcb = _small_4layer(tmp_path)
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "M = pcbnew.FromMM\n"
        "def seg(net, x1, y1, x2, y2):\n"
        "    t = pcbnew.PCB_TRACK(b); t.SetLayer(pcbnew.F_Cu); t.SetWidth(M(0.2))\n"
        "    t.SetStart(pcbnew.VECTOR2I(M(x1), M(y1)))\n"
        "    t.SetEnd(pcbnew.VECTOR2I(M(x2), M(y2)))\n"
        "    t.SetNet(b.FindNet(net)); b.Add(t)\n"
        "seg('GND', 53.0, 33.0, 57.0, 33.0)\n"
        "seg('/OUT', 52.3, 32.55, 55.0, 32.55)\n"
        "seg('/OUT', 52.3, 33.45, 55.0, 33.45)\n"
        "seg('/OUT', 52.3, 32.55, 52.3, 33.45)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    named = [
        i["pos"]
        for v in drc_json(pcb).get("unconnected_items", [])
        for i in v["items"]
        if i["description"].startswith("Track [GND]")
    ]
    assert named and all(abs(p["x"] - 53.0) < 0.01 for p in named)

    report = stitch(pcb, ["GND"], search_mm=1.5)
    assert not [u for u in report.unplaced if u.startswith("GND@")]
    assert not any(
        i["description"].startswith("Track [GND]")
        for v in drc_json(pcb).get("unconnected_items", [])
        for i in v["items"]
    )
    assert [v for v in drc_json(pcb)["violations"] if v["type"] in SPACING] == []


@pytest.mark.kicad
def test_join_draws_each_pad_pair_straight_out_then_across(tmp_path):
    """join connects pad n of one part to pad n of another (or pad N+1-n
    with mirror) with three tracks: out of each pad towards the other part
    for `lead`, then straight across. A single-layer flex is exactly this,
    and an autorouter joining multi-pin nets as trees cannot do it without
    crossings."""
    from kforge.board import join
    from kforge.kicad import drc_json

    pcb = tmp_path / "join.kicad_pcb"
    sync(
        FIX / "board" / "join.net",
        pcb,
        placements={"J1": (5.0, 5.0, 0.0, "F"), "J2": (25.0, 12.62, 180.0, "F")},
    )
    report = join(pcb, "J1", "J2", mirror=True, lead_mm=3.0, width_mm=0.25)
    assert report.tracks == 12 and report.unplaced == []
    drc = drc_json(pcb)
    assert drc.get("unconnected_items", []) == []
    assert not [
        v
        for v in drc["violations"]
        if v["type"] in ("shorting_items", "tracks_crossing", "clearance")
    ]


@pytest.mark.kicad
def test_join_leads_leave_each_pad_along_its_part_not_towards_the_other(tmp_path):
    """The lead runs straight out along the part's own axis; only the middle
    run crosses over. A lead aimed at the other part's origin sloped with
    any offset between them: on dyad.ink's Rev B hinge flex, a 1.5 mm jog
    tilted each lead 0.2 mm towards the flex's edge (2026-12-14)."""
    import math
    import re

    from kforge.board import join

    pcb = tmp_path / "join.kicad_pcb"
    sync(
        FIX / "board" / "join.net",
        pcb,
        placements={"J1": (5.0, 5.0, 0.0, "F"), "J2": (25.0, 12.62, 180.0, "F")},
    )
    join(pcb, "J1", "J2", mirror=True, lead_mm=3.0, width_mm=0.25)
    num = r"(-?[\d.]+)"
    segments = [
        tuple(map(float, m))
        for m in re.findall(
            rf"\(segment\s*\(start {num} {num}\)\s*\(end {num} {num}\)", pcb.read_text()
        )
    ]
    assert len(segments) == 12
    # Out of each pad and into the other: 3.0 long and level.
    leads = [
        g for g in segments if abs(math.hypot(g[2] - g[0], g[3] - g[1]) - 3.0) < 0.01
    ]
    assert len(leads) == 8
    assert all(abs(y1 - y0) < 0.001 for _, y0, _, y1 in leads)


@pytest.mark.kicad
def test_join_with_pads_draws_only_those_pairs(tmp_path):
    """A coaxial receptacle's centre pin is the one track to draw; its
    ground pads share one number and belong to the pour. pads limits join
    to the pairs it names."""
    from kforge.board import join
    from kforge.kicad import drc_json

    pcb = tmp_path / "join.kicad_pcb"
    sync(
        FIX / "board" / "join.net",
        pcb,
        placements={"J1": (5.0, 5.0, 0.0, "F"), "J2": (25.0, 12.62, 180.0, "F")},
    )
    report = join(pcb, "J1", "J2", mirror=True, lead_mm=3.0, width_mm=0.25, pads=["1"])
    assert report.tracks == 3
    unconnected = {
        i["description"].split("[")[1].split("]")[0]
        for v in drc_json(pcb).get("unconnected_items", [])
        for i in v["items"]
    }
    assert "A" not in unconnected and {"B", "C"} <= unconnected


@pytest.mark.kicad
def test_join_refuses_a_pad_the_part_does_not_have(tmp_path):
    from kforge.board import join

    pcb = tmp_path / "join.kicad_pcb"
    sync(
        FIX / "board" / "join.net",
        pcb,
        placements={"J1": (5.0, 5.0, 0.0, "F"), "J2": (25.0, 12.62, 180.0, "F")},
    )
    with pytest.raises(ForgeError, match="J1 has no pad 9"):
        join(pcb, "J1", "J2", mirror=True, lead_mm=3.0, width_mm=0.25, pads=["9"])


@pytest.mark.kicad
def test_join_refuses_a_pair_on_two_nets(tmp_path):
    """Pairing the wrong pads would short two nets; join says which."""
    from kforge.board import join

    pcb = tmp_path / "join.kicad_pcb"
    sync(
        FIX / "board" / "join.net",
        pcb,
        placements={"J1": (5.0, 5.0, 0.0, "F"), "J2": (25.0, 12.62, 180.0, "F")},
    )
    with pytest.raises(ForgeError, match="J1:1 is on A but J2:1 is on D"):
        join(pcb, "J1", "J2", mirror=False, lead_mm=3.0, width_mm=0.25)


def _pro(tmp_path, net_settings):
    import json

    pro = tmp_path / "b.kicad_pro"
    pro.write_text(json.dumps({"net_settings": net_settings}))
    return tmp_path / "b.kicad_pcb"


def _line(x1, y1, x2, y2, layer="K"):
    from kforge.board.dxf import DxfEntity

    return DxfEntity("line", layer, x1=x1, y1=y1, x2=x2, y2=y2)


def test_a_keep_out_loop_keeps_its_shape():
    """A parts keep-out was each loop's bounding box: an L round a corner
    blocked the whole square, and a round one over an LED field the board."""
    from kforge.board import _loop_points

    ell = [_line(0, 0, 4, 0), _line(4, 0, 4, 1), _line(1, 1, 4, 1),
           _line(1, 1, 1, 3), _line(0, 3, 1, 3), _line(0, 0, 0, 3)]  # fmt: skip
    pts = _loop_points(ell)
    assert len(pts) == 6
    assert sorted(pts) == sorted([(0, 0), (4, 0), (4, 1), (1, 1), (1, 3), (0, 3)])


def test_a_round_keep_out_stays_round():
    from kforge.board import _loop_points
    from kforge.board.dxf import DxfEntity

    pts = _loop_points([DxfEntity("circle", "K", cx=5, cy=5, r=2)])
    assert len(pts) >= 32
    assert all(abs(math.hypot(x - 5, y - 5) - 2) < 1e-6 for x, y in pts)


def _widths(pcb, net):
    return sorted({round(t.width_mm, 3) for t in load_pcb(pcb).tracks if t.net == net})


@pytest.mark.kicad
def test_widen_widens_a_net_s_tracks_and_leaves_other_nets_alone(tmp_path):
    """A router leaves a power net at its class width. widen takes each of
    that net's tracks to the asked width where it clears other copper, and
    touches no other net."""
    from kforge.board import fanout, widen
    from kforge.kicad import drc_json

    pcb = _small_4layer(tmp_path)
    fanout(pcb, ["R3"], width_mm=0.2, length_mm=1.0, via=False)
    assert _widths(pcb, "/OUT") == [0.2]
    report = widen(pcb, ["/OUT"], width_mm=0.3)
    assert report.tracks >= 1 and report.unplaced == []
    assert _widths(pcb, "/OUT") == [0.3]
    assert _widths(pcb, "/Net-(D1-A)") == [0.2]
    assert [v for v in drc_json(pcb)["violations"] if v["type"] in SPACING] == []


@pytest.mark.kicad
def test_widen_stops_short_of_another_net_s_copper(tmp_path):
    """Asked for more than fits beside another net's pad, a track gets the
    widest step that still clears it, never less than it had, and KiCad's
    DRC stays clean."""
    from kforge.board import fanout, widen
    from kforge.kicad import drc_json

    placements = {
        "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
        "R1": (10.0, 25.0, 0.0, "F"), "R2": (32.0, 26.2, 0.0, "F"),
        "R3": (30.0, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
        "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 0.0, "F"),
    }  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE, placements=placements, copper_layers=4)
    # R3's stub on its D1 side runs along R2's pads.
    fanout(pcb, ["R3"], width_mm=0.2, length_mm=3.0, via=False)
    report = widen(pcb, ["/Net-(D1-A)"], width_mm=3.0)
    assert report.unplaced == []
    assert 0.2 < max(_widths(pcb, "/Net-(D1-A)")) < 3.0
    assert _widths(pcb, "/OUT") == [0.2]
    assert [v for v in drc_json(pcb)["violations"] if v["type"] in SPACING] == []


@pytest.mark.kicad
def test_widen_necks_down_to_the_pad_a_track_enters(tmp_path):
    """A track wider than the pad it enters heats that end of a two-pad part
    faster in reflow and can tombstone it. widen keeps the last stretch into
    a pad no wider than the pad's narrow side and widens the rest."""
    from kforge.board import fanout, widen

    pcb = _small_4layer(tmp_path)
    fanout(pcb, ["R3"], width_mm=0.2, length_mm=3.0, via=False)
    widen(pcb, ["/OUT"], width_mm=2.0)
    design = load_pcb(pcb)
    (land,) = [x for x in design.parts["R3"].lands if x.net == "/OUT"]
    narrow = min(land.size_x_mm, land.size_y_mm)
    widths = _widths(pcb, "/OUT")
    assert len(widths) == 2
    assert widths[0] <= narrow < widths[1]


@pytest.mark.kicad
def test_widen_never_cuts_a_pour_off_a_pad(tmp_path):
    """A GND pour reaches TP1 only through a 1 mm gap in a VBUS wall
    (tests/fixtures/board/widen-pinch.kicad_pcb, drawn and filled with
    KiCad 10's pcbnew). Widened to 0.5 mm, the wall leaves the pour a
    channel narrower than it fills, and the refill cut TP1 off, as VBUS
    did to a GND pad on MRBP. widen steps back the tracks that narrow the
    channel and keeps every connection; the rest of the wall stays wide."""
    from kforge.board import widen
    from kforge.kicad import drc_json

    pcb = tmp_path / "pinch.kicad_pcb"
    pcb.write_bytes(
        (Path(__file__).parent / "fixtures/board/widen-pinch.kicad_pcb").read_bytes()
    )
    assert drc_json(pcb, refill=True).get("unconnected_items", []) == []
    report = widen(pcb, ["VBUS"], width_mm=0.5)
    assert report.unplaced == []
    after = drc_json(pcb)
    assert after.get("unconnected_items", []) == []
    assert [v for v in after["violations"] if v["type"] in SPACING] == []
    assert max(_widths(pcb, "VBUS")) == 0.5
    assert min(_widths(pcb, "VBUS")) < 0.5


# --- a router that fails must not cost the board its routing


def _board_with_one_loose_track(tmp_path) -> Path:
    """The small board with a single unlocked track on it."""
    import kforge.board
    from kforge.board import kicad_python

    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE)
    script = tmp_path / "track.py"
    script.write_text(
        "import os, sys, pcbnew\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "M = pcbnew.FromMM\n"
        "t = pcbnew.PCB_TRACK(b)\n"
        "t.SetStart(pcbnew.VECTOR2I(M(2), M(2))); t.SetEnd(pcbnew.VECTOR2I(M(8), M(2)))\n"
        "t.SetWidth(M(0.2)); t.SetLayer(pcbnew.F_Cu); b.Add(t)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "sys.stdout.flush(); os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    _ = kforge.board  # imported for kicad_python's module
    assert len(load_pcb(pcb).tracks) == 1
    return pcb


def _fake_java(tmp_path, on_jar: str) -> Path:
    import stat

    java = tmp_path / "java"
    java.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  -version) echo 'openjdk version \"25.0.1\"' >&2 ;;\n"
        f"  *) {on_jar} ;;\n"
        "esac\n"
    )
    java.chmod(java.stat().st_mode | stat.S_IEXEC)
    return java


def _router_input(tmp_path, pcb, monkeypatch, **route_args) -> str:
    """What board route hands Freerouting for pcb: a stand-in router keeps
    it and fails, so the board is left as it was."""
    from kforge.board import route

    tmp_path.mkdir(exist_ok=True)
    kept = tmp_path / "given.dsn"
    # route runs java [JVM options] -jar JAR -de DSN ...: the DSN follows -de.
    java = _fake_java(
        tmp_path,
        f'while [ "$1" != -de ]; do shift; done; cp "$2" "{kept}"; exit 1',
    )
    monkeypatch.setenv("KFORGE_JAVA", str(java))
    jar = tmp_path / "freerouting.jar"
    jar.write_bytes(b"")
    before = pcb.read_bytes()
    with pytest.raises(ForgeError, match="Freerouting failed"):
        route(pcb, jar=jar, **route_args)
    assert pcb.read_bytes() == before
    return kept.read_text()


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_router_that_fails_leaves_the_boards_routing_alone(tmp_path, monkeypatch):
    """route --fresh deleted the unlocked tracks and saved the board before
    Freerouting ran. A failed router, a missing Java or a timeout then left
    a board on disk with no routing."""
    from kforge.board import route

    pcb = _board_with_one_loose_track(tmp_path)
    monkeypatch.setenv(
        "KFORGE_JAVA", str(_fake_java(tmp_path, "echo boom >&2; exit 1"))
    )
    jar = tmp_path / "freerouting.jar"
    jar.write_bytes(b"")
    with pytest.raises(ForgeError, match="Freerouting failed"):
        route(pcb, jar=jar, fresh=True)
    assert len(load_pcb(pcb).tracks) == 1


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_router_that_hangs_is_an_error_not_a_traceback(tmp_path, monkeypatch):
    from kforge.board import route

    pcb = _board_with_one_loose_track(tmp_path)
    monkeypatch.setenv("KFORGE_JAVA", str(_fake_java(tmp_path, "sleep 30")))
    jar = tmp_path / "freerouting.jar"
    jar.write_bytes(b"")
    with pytest.raises(ForgeError, match="still running after 1 s"):
        route(pcb, jar=jar, fresh=True, timeout_s=1)
    assert len(load_pcb(pcb).tracks) == 1


# --- a DXF's units and drawing plane


def _dxf(tmp_path, body: str, units: str | None = None) -> Path:
    header = (
        f"  0\nSECTION\n  2\nHEADER\n  9\n$INSUNITS\n 70\n{units}\n  0\nENDSEC\n"
        if units is not None
        else ""
    )
    p = tmp_path / "o.dxf"
    p.write_text(
        header + "  0\nSECTION\n  2\nENTITIES\n" + body + "  0\nENDSEC\n  0\nEOF\n"
    )
    return p


_LINE = "  0\nLINE\n  8\nOUTLINE\n 10\n0.0\n 20\n0.0\n 11\n1.0\n 21\n2.0\n"
_CIRCLE = "  0\nCIRCLE\n  8\nOUTLINE\n 10\n1.0\n 20\n1.0\n 40\n0.5\n"


def test_a_dxf_that_says_nothing_about_units_is_millimetres(tmp_path):
    (line,) = read_dxf(_dxf(tmp_path, _LINE))
    assert (line.x2, line.y2) == (1.0, 2.0)


def test_a_dxf_in_millimetres_is_read_as_drawn(tmp_path):
    (line,) = read_dxf(_dxf(tmp_path, _LINE, units="4"))
    assert (line.x2, line.y2) == (1.0, 2.0)


def test_a_dxf_in_inches_is_scaled_not_shrunk(tmp_path):
    """An outline exported in inches came in 25.4 times too small, with no
    error: a 2 inch board became a 2 mm one."""
    line, circle = read_dxf(_dxf(tmp_path, _LINE + _CIRCLE, units="1"))
    assert (line.x2, line.y2) == pytest.approx((25.4, 50.8))
    assert (circle.cx, circle.cy, circle.r) == pytest.approx((25.4, 25.4, 12.7))


@pytest.mark.parametrize(
    ("units", "name"), [("0", "no unit"), ("2", "feet"), ("6", "metres")]
)
def test_a_dxf_in_any_other_unit_is_refused(tmp_path, units, name):
    with pytest.raises(ForgeError, match=name):
        read_dxf(_dxf(tmp_path, _LINE, units=units))


def test_an_entity_drawn_on_the_back_of_the_plane_is_refused(tmp_path):
    """A CIRCLE whose extrusion points down (0, 0, -1) has its x mirrored.
    Read as drawn it lands on the wrong side of the board."""
    flipped = _CIRCLE + "210\n0.0\n220\n0.0\n230\n-1.0\n"
    with pytest.raises(ForgeError, match="extrusion"):
        read_dxf(_dxf(tmp_path, flipped))


def test_the_default_extrusion_written_out_is_fine(tmp_path):
    plain = _CIRCLE + "210\n0.0\n220\n0.0\n230\n1.0\n"
    (circle,) = read_dxf(_dxf(tmp_path, plain))
    assert circle.cx == 1.0


# --- a locked footprint stays where it is


def _lock(tmp_path, pcb, ref) -> None:
    from kforge.board import kicad_python

    script = tmp_path / "lock.py"
    script.write_text(
        "import os, sys, pcbnew\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        f"b.FindFootprintByReference({ref!r}).SetLocked(True)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "sys.stdout.flush(); os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)


_WHERE = {"R1": (10.0, 20.0, 0.0, "F"), "R2": (15.0, 20.0, 0.0, "F")}


def _placed_and_locked(tmp_path) -> Path:
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE, placements=_WHERE)
    _lock(tmp_path, pcb, "R1")
    assert load_pcb(pcb).parts["R1"].locked
    return pcb


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_placement_that_would_move_a_locked_part_is_refused(tmp_path):
    """Nothing in kforge read a footprint's lock. A lock is someone saying
    'do not move this', and a placement file moved it anyway."""
    pcb = _placed_and_locked(tmp_path)
    before = pcb.read_bytes()
    moved = {**_WHERE, "R1": (12.0, 20.0, 0.0, "F"), "R2": (18.0, 20.0, 0.0, "F")}
    with pytest.raises(ForgeError, match=r"R1 is locked") as e:
        sync(SMALL, pcb, outline=OUTLINE, placements=moved)
    # The reason alone: no "board sync failed", no wxWidgets assert in front.
    assert str(e.value).startswith("R1 is locked on the board")
    assert "Unlock in KiCad" in str(e.value)
    # Refused before anything was written: R2 has not moved either.
    assert pcb.read_bytes() == before


@pytest.mark.kicad
@pytest.mark.pcbnew
@pytest.mark.parametrize(
    "change",
    [(10.0, 20.0, 90.0, "F"), (10.0, 20.0, 0.0, "B")],
    ids=["turned", "flipped"],
)
def test_turning_or_flipping_a_locked_part_is_moving_it(tmp_path, change):
    pcb = _placed_and_locked(tmp_path)
    with pytest.raises(ForgeError, match="R1 is locked"):
        sync(SMALL, pcb, outline=OUTLINE, placements={**_WHERE, "R1": change})


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_placement_that_agrees_with_a_locked_part_is_fine(tmp_path):
    """The same placement file is replayed on every sync. Locking a part
    where the file already puts it must not stop the next sync."""
    pcb = _placed_and_locked(tmp_path)
    report = sync(SMALL, pcb, outline=OUTLINE, placements=_WHERE)
    assert "R1" in report.placed
    r1 = load_pcb(pcb).parts["R1"]
    assert r1.locked


def _ref_labels(pcb) -> dict[str, tuple[str, str, str]]:
    """Each reference label as the board file holds it: where it is, the
    layer it is on, and its text size and stroke."""
    import re

    found = {}
    pattern = (
        r'\(property "Reference" "([^"]+)"\s*\(at ([^)]*)\)'
        r'.*?\(layer "([^"]+)"\).*?(\(size [^)]*\)\s*\(thickness [^)]*\))'
    )
    for ref, at, layer, font in re.findall(pattern, pcb.read_text(), flags=re.DOTALL):
        found[ref] = (at, layer, " ".join(font.split()))
    return found


_CROWDED = {
    "J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "F"),
    "R1": (10.0, 25.0, 0.0, "F"), "R2": (10.0, 24.2, 0.0, "F"),
    "R3": (11.9, 25.0, 0.0, "F"), "C1": (10.0, 5.0, 0.0, "F"),
    "C2": (15.0, 5.0, 0.0, "F"), "D1": (30.0, 5.0, 90.0, "B"),
}  # fmt: skip


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_replaced_footprint_keeps_its_label_where_labels_put_it(tmp_path):
    """Sync replaced U1 and U2 with new copies of their footprints, which
    came back with the library's reference label on silk: seven overlaps
    that kforge board labels had long since cleared (MRBP v3, 2026-10-17).
    Where a label sits is a decision made on the board, like where the part
    sits, so it survives the replace."""
    from kforge.board import labels

    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE, placements=_CROWDED)
    stock = _ref_labels(pcb)
    labels(pcb)
    placed = _ref_labels(pcb)
    assert placed != stock and set(placed) == set(_CROWDED)
    assert placed["D1"][1] == "B.SilkS"  # one on the back, turned

    report = sync(SMALL, pcb, outline=OUTLINE, placements=_CROWDED, refresh=True)
    assert sorted(report.replaced) == sorted(_CROWDED)
    assert _ref_labels(pcb) == placed

    # A different footprint for the part is the case that started it.
    changed = tmp_path / "changed.net"
    changed.write_text(
        SMALL.read_text().replace(
            '(comp (ref "R1")\n\t\t\t(value "10k")\n\t\t\t(footprint "Resistor_SMD:R_0603_1608Metric")',
            '(comp (ref "R1")\n\t\t\t(value "10k")\n\t\t\t(footprint "Resistor_SMD:R_0603_1608Metric_Pad0.98x0.95mm_HandSolder")',
        )
    )
    assert "HandSolder" in changed.read_text()
    assert sync(changed, pcb, outline=OUTLINE, placements=_CROWDED).replaced == ["R1"]
    assert _ref_labels(pcb) == placed


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_replaced_footprint_keeps_its_lock(tmp_path):
    pcb = _placed_and_locked(tmp_path)
    report = sync(SMALL, pcb, outline=OUTLINE, placements=_WHERE, refresh=True)
    assert "R1" in report.replaced
    parts = load_pcb(pcb).parts
    assert parts["R1"].locked and not parts["R2"].locked


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_the_layout_report_says_which_parts_are_locked(tmp_path):
    from kforge.board.place import board_layout

    pcb = _placed_and_locked(tmp_path)
    parts = board_layout(pcb).parts
    assert parts["R1"]["locked"] is True and parts["R2"]["locked"] is False


# --- a footprint knows which schematic symbol it is


def _schematic_paths(pcb) -> dict:
    from kforge.sexpr import parse

    out = {}
    for fp in parse(pcb.read_text()).all("footprint"):
        ref = next(p.atom(1) for p in fp.all("property") if p.atom(0) == "Reference")
        out[ref] = tuple(
            node.atom() if (node := fp.first(key)) is not None else None
            for key in ("path", "sheetname", "sheetfile")
        )
    return out


@pytest.mark.kicad
def test_a_footprint_points_at_its_schematic_symbol(tmp_path):
    """KiCad's Update PCB from Schematic matches a footprint to a symbol by
    this path, and cross-probing follows it. A board synced without it has
    every footprint unlinked."""
    from tests.test_sch_netlist import R1, R2A, SHEET, _hier

    net = tmp_path / "amp.net"
    net.write_text(_hier("Eeschema 10.0.8"))
    pcb = tmp_path / "amp.kicad_pcb"
    sync(net, pcb)
    assert _schematic_paths(pcb) == {
        "R1": (f"/{R1}", "/", "amp.kicad_sch"),
        "R2": (f"/{SHEET}/{R2A}", "/power/", "power.kicad_sch"),
    }


@pytest.mark.kicad
def test_a_board_synced_before_gains_its_paths_and_keeps_its_places(tmp_path):
    from tests.test_sch_netlist import R1, _hier

    net = tmp_path / "amp.net"
    net.write_text(_hier("SKiDL (2.3.0)"))
    pcb = tmp_path / "amp.kicad_pcb"
    sync(net, pcb, placements={"R1": (10.0, 5.0, 90.0, "F")})
    assert _schematic_paths(pcb)["R1"][0] is None
    was = load_pcb(pcb).parts["R1"]
    net.write_text(_hier("Eeschema 10.0.8"))
    report = sync(net, pcb)
    assert report.added == [] and report.replaced == []
    assert _schematic_paths(pcb)["R1"] == (f"/{R1}", "/", "amp.kicad_sch")
    r1 = load_pcb(pcb).parts["R1"]
    assert r1.rotation_deg == 90.0
    assert (r1.x_mm, r1.y_mm, r1.rotation_deg) == (
        was.x_mm,
        was.y_mm,
        was.rotation_deg,
    )


@pytest.mark.kicad
def test_a_netlist_from_another_tool_leaves_a_footprints_path_alone(tmp_path):
    """A SKiDL netlist cannot say which symbol a part is. Syncing from one
    must not unlink a board KiCad has linked, even where the footprint is
    replaced by a fresh copy."""
    from tests.test_sch_netlist import R1, _hier

    net = tmp_path / "amp.net"
    net.write_text(_hier("Eeschema 10.0.8"))
    pcb = tmp_path / "amp.kicad_pcb"
    sync(net, pcb)
    net.write_text(_hier("SKiDL (2.3.0)"))
    sync(net, pcb)
    assert _schematic_paths(pcb)["R1"] == (f"/{R1}", "/", "amp.kicad_sch")
    report = sync(net, pcb, refresh=True)
    assert "R1" in report.replaced
    assert _schematic_paths(pcb)["R1"] == (f"/{R1}", "/", "amp.kicad_sch")


# --- commands that edit a board in place say what changed, and can be tried


def _three_tracks(tmp_path):
    """A board with two free tracks and one locked."""
    import subprocess

    from kforge.board import kicad_python

    pcb = _small_4layer(tmp_path)
    script = tmp_path / "plant.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "M = pcbnew.FromMM\n"
        "for net, y, locked in (('GND', 30, False), ('+5V', 32, False), ('+5V', 34, True)):\n"
        "    t = pcbnew.PCB_TRACK(b); t.SetLayer(pcbnew.F_Cu); t.SetWidth(M(0.2))\n"
        "    t.SetStart(pcbnew.VECTOR2I(M(22), M(y))); t.SetEnd(pcbnew.VECTOR2I(M(26), M(y)))\n"
        "    t.SetNet(b.FindNet(net)); t.SetLocked(locked); b.Add(t)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    return pcb


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_unroute_says_what_it_removed_and_what_it_left(tmp_path, capsys):
    """It printed only what was left, so a board that lost its routing by
    mistake gave no sign of how much went."""
    from kforge.cli import main

    pcb = _three_tracks(tmp_path)
    assert main(["board", "unroute", "--pcb", str(pcb)]) == 0
    out = capsys.readouterr().out
    assert "removed 2 tracks and 0 vias" in out
    assert "1 track and 0 vias left" in out
    assert pcb.read_text().count("(segment") == 1


@pytest.mark.kicad
@pytest.mark.pcbnew
@pytest.mark.parametrize(
    "command, says",
    [
        (["unroute"], "removed 2 tracks and 0 vias"),
        (["unroute", "--all"], "removed 3 tracks and 0 vias"),
        (["clean"], "removed 0 dangling via(s), 3 track(s)"),
        (["labels"], "placed "),
    ],
)
def test_a_dry_run_says_what_would_change_and_writes_nothing(
    tmp_path, capsys, command, says
):
    from kforge.cli import main

    pcb = _three_tracks(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert main(["board", *command, "--pcb", str(pcb), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert says in out
    assert f"dry run: {pcb} was not changed" in out
    # The board, its project and everything beside them, byte for byte, and
    # nothing new left behind.
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    # The copy it worked on is not named anywhere: it is gone.
    assert "kforge-dry-run" not in out


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_dry_run_and_a_real_run_report_the_same(tmp_path, capsys):
    from kforge.cli import main

    pcb = _three_tracks(tmp_path)
    main(["board", "clean", "--pcb", str(pcb), "--dry-run"])
    tried = capsys.readouterr().out.splitlines()[0]
    main(["board", "clean", "--pcb", str(pcb)])
    done = capsys.readouterr().out.splitlines()[0]
    assert tried.split(" (dry run")[0] == done.split(" ->")[0]


def test_every_command_that_edits_a_board_in_place_takes_dry_run(capsys):
    from kforge.cli import build_parser

    for name in (
        "stitch",
        "fanout",
        "join",
        "unroute",
        "clean",
        "fixvias",
        "widen",
        "labels",
    ):
        with pytest.raises(SystemExit) as stop:
            build_parser().parse_args(["board", name, "--help"])
        assert stop.value.code == 0
        assert "--dry-run" in capsys.readouterr().out, name


@pytest.mark.parametrize("argv, track", [([], None), (["--track", "0.3"], 0.3)])
def test_stitch_takes_its_track_width_from_the_command_line(
    tmp_path, monkeypatch, argv, track
):
    """No --track: each net's class track width (None to stitch)."""
    from kforge.board import StitchReport
    from kforge.cli import main

    seen = {}

    def fake(pcb, nets, **kw):
        seen.update(kw)
        return StitchReport(vias=0, tracks=0, unplaced=[])

    monkeypatch.setattr("kforge.board.stitch", fake)
    pcb = tmp_path / "t.kicad_pcb"
    pcb.write_text(_TINY)
    main(["board", "stitch", "--pcb", str(pcb), "--net", "GND", *argv])
    assert seen["track_mm"] == track


# --- a net or a part the board does not have is refused, not taken as done

_TINY = (
    '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))'
    ' (footprint "R_0603" (layer "F.Cu") (at 5 5)'
    ' (property "Reference" "R1") (property "Value" "10k")'
    ' (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (net "GND"))'
    ' (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (net "/power/VBUS"))))'
)


@pytest.mark.parametrize(
    "argv, names",
    [
        (["stitch", "--net", "GND", "--net", "GDN"], "no net named GDN"),
        (["widen", "--net", "VBUS", "--width", "0.5"], "no net named VBUS"),
        (["unroute", "--net", "NOPE", "--net", "NADA"], "no net named NOPE, NADA"),
        (["fanout", "--ref", "U9"], "no part U9"),
        (["fanout", "--ref", "R1", "--net", "NOPE"], "no net named NOPE"),
        (["join", "--from", "R1", "--to", "J9"], "no part J9"),
    ],
)
def test_a_net_or_part_the_board_lacks_is_refused_before_anything_runs(
    tmp_path, capsys, argv, names
):
    """A mistyped net name printed "stitched: 0 vias" and exit 0, which
    reads as work done. No KiCad is needed to see the name is not there."""
    from kforge.cli import main

    pcb = tmp_path / "t.kicad_pcb"
    pcb.write_text(_TINY)
    assert main(["board", *argv, "--pcb", str(pcb)]) == 2
    err = capsys.readouterr().err
    assert f"t.kicad_pcb has {names}" in err
    assert pcb.read_text() == _TINY


# --- a step that cannot run says why in a sentence


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_labels_on_a_board_with_no_outline_says_so(tmp_path):
    """pcbnew crashed looking for an outline that is not there, and the
    error was "killed by signal 11"."""
    from kforge.board import labels

    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb)
    before = pcb.read_bytes()
    with pytest.raises(ForgeError, match="no closed outline on Edge.Cuts"):
        labels(pcb)
    assert pcb.read_bytes() == before


def test_join_needs_two_parts(tmp_path, capsys):
    from kforge.cli import main

    pcb = tmp_path / "t.kicad_pcb"
    pcb.write_text(_TINY)
    assert main(["board", "join", "--from", "R1", "--to", "R1", "--pcb", str(pcb)]) == 2
    assert "join needs two parts; R1 was given as both" in capsys.readouterr().err


@pytest.mark.kicad
def test_join_between_parts_on_one_spot_says_so(tmp_path):
    """Two parts a sync has just added sit on the same spot. join divided
    by the distance between them and ended in a ZeroDivisionError."""
    from kforge.board import join

    pcb = tmp_path / "small.kicad_pcb"
    # Sync parks unplaced parts apart now, so put the two on one spot.
    sync(
        SMALL,
        pcb,
        placements={"R1": (10.0, 10.0, 0.0, "F"), "R2": (10.0, 10.0, 0.0, "F")},
    )
    with pytest.raises(ForgeError, match="R1 and R2 are on the same spot"):
        join(pcb, "R1", "R2", mirror=True, pads=["2"])  # both on /DISCH


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_a_file_kicad_cannot_open_as_a_board_is_one_line(tmp_path):
    """pcbnew hands back nothing for a board it cannot read, and every
    step then failed on None with a traceback. (Reached through the DSN
    export, a step that opens the board in pcbnew straight away; unroute no
    longer opens a board it has nothing to remove from, and labels reads
    the board in kforge first.)"""
    from kforge.board import _run

    pcb = tmp_path / "t.kicad_pcb"
    pcb.write_text(_TINY)  # readable by kforge, too little for KiCad
    with pytest.raises(
        ForgeError, match="^KiCad could not open t.kicad_pcb as a board$"
    ):
        _run({"pcb": str(pcb), "dsn": str(tmp_path / "t.dsn")}, "export_dsn")


# --- the drawing frame is kforge's own, not a setting someone else moves


def _move_drill_origin(pcb, tmp_path, dx_mm, dy_mm):
    """Move the board's Drill/Place file origin, as File > Fabrication
    Outputs guides tell a person to do in KiCad before exporting."""
    import subprocess

    from kforge.board import kicad_python

    script = tmp_path / "move_origin.py"
    script.write_text(
        "import pcbnew, os\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "ds = b.GetDesignSettings()\n"
        "o = ds.GetAuxOrigin()\n"
        f"ds.SetAuxOrigin(pcbnew.VECTOR2I(o.x + pcbnew.FromMM({dx_mm}), o.y + pcbnew.FromMM({dy_mm})))\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)


def _where(pcb):
    design = load_pcb(pcb)
    box = design.outline
    assert box is not None
    parts = {
        ref: (round(p.x_mm, 4), round(p.y_mm, 4)) for ref, p in design.parts.items()
    }
    return (round(box.min_x_mm, 4), round(box.min_y_mm, 4)), parts


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_moving_the_drill_origin_does_not_move_the_next_sync(tmp_path):
    """sync kept its frame in the Drill/Place origin. Someone who moved that
    origin, as fab guides advise, had the next sync redraw the outline and
    put every placed part in the new frame, while the tracks stayed."""
    pcb = tmp_path / "small.kicad_pcb"
    placements = {"U1": (30.0, 20.0, 0.0, "F"), "R1": (5.0, 5.0, 0.0, "F")}
    sync(SMALL, pcb, outline=OUTLINE, placements=placements)
    before = _where(pcb)
    _move_drill_origin(pcb, tmp_path, 7.0, 3.0)
    sync(SMALL, pcb, outline=OUTLINE, placements=placements)
    assert _where(pcb) == before


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_packing_reads_the_board_in_the_same_frame_after_the_origin_moves(tmp_path):
    """`board place` reads where everything is, in the drawing's frame, and
    sync puts its answers back in that frame: the two must agree."""
    from kforge.board.place import board_layout

    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE, placements={"U1": (30.0, 20.0, 0.0, "F")})
    before = board_layout(pcb).parts["U1"]["pos"]
    _move_drill_origin(pcb, tmp_path, 7.0, 3.0)
    assert board_layout(pcb).parts["U1"]["pos"] == before == [30.0, 20.0]


def _frame_variable(pcb):
    import json

    pro = json.loads(pcb.with_suffix(".kicad_pro").read_text())
    return pro.get("text_variables", {}).get("KFORGE_FRAME_NM")


@pytest.mark.kicad
def test_the_frame_is_kept_in_the_project_file_beside_its_rules(tmp_path):
    """A text variable of the project: KiCad keeps those through every
    save and shows them in Board Setup. A property set on the board from
    Python is overwritten from the project the next time it is loaded."""
    import json

    pro = tmp_path / "small.kicad_pro"
    pro.write_text(json.dumps({
        "board": {"design_settings": {"rules": {"min_clearance": 0.123}}},
        "meta": {"filename": "small.kicad_pro", "version": 3},
        "text_variables": {"REV": "A"},
    }, indent=2) + "\n")  # fmt: skip
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE)
    after = json.loads(pro.read_text())
    assert after["text_variables"]["REV"] == "A"
    assert after["board"]["design_settings"]["rules"]["min_clearance"] == 0.123
    x, y = (int(n) for n in after["text_variables"]["KFORGE_FRAME_NM"].split(","))
    box = load_pcb(pcb).outline
    assert box is not None
    # The frame's origin is the drawing's: the outline's bottom-left corner.
    assert (x / 1e6, y / 1e6) == (
        pytest.approx(box.min_x_mm),
        pytest.approx(box.max_y_mm),
    )
    # KiCad rewrites the project when it saves an existing board. What was
    # there is still there after a second sync.
    sync(SMALL, pcb, outline=OUTLINE)
    again = json.loads(pro.read_text())
    assert again["text_variables"] == after["text_variables"]
    assert again["board"]["design_settings"]["rules"]["min_clearance"] == 0.123


@pytest.mark.kicad
def test_a_board_with_no_project_file_gets_one_holding_its_frame(tmp_path):
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE)
    assert _frame_variable(pcb) is not None


@pytest.mark.kicad
def test_a_board_synced_before_the_frame_was_kept_takes_it_from_the_origin(tmp_path):
    """A board from an older kforge has no frame recorded. Its Drill/Place
    origin is the frame, as it was then, and the next sync records it so
    that the board stops depending on it."""
    import json

    pcb = tmp_path / "small.kicad_pcb"
    placements = {"U1": (30.0, 20.0, 0.0, "F")}
    sync(SMALL, pcb, outline=OUTLINE, placements=placements)
    recorded = _frame_variable(pcb)
    # As an older kforge left it: no record.
    pro = pcb.with_suffix(".kicad_pro")
    data = json.loads(pro.read_text())
    del data["text_variables"]["KFORGE_FRAME_NM"]
    pro.write_text(json.dumps(data, indent=2) + "\n")
    before = _where(pcb)
    sync(SMALL, pcb, outline=OUTLINE, placements=placements)
    assert _where(pcb) == before
    assert _frame_variable(pcb) == recorded


# --- board route --net


def test_route_net_refuses_fresh(tmp_path):
    from kforge.board import route

    jar = tmp_path / "freerouting.jar"
    jar.write_text("")
    with pytest.raises(ForgeError, match="one or the other"):
        route(tmp_path / "b.kicad_pcb", jar=jar, fresh=True, nets=["SDA"])


@pytest.mark.kicad
@pytest.mark.skipif(
    not FREEROUTING.exists() or _java_major() < 25,
    reason="needs Freerouting 2.4 cached and Java 25 (KFORGE_JAVA)",
)
def test_route_net_routes_that_net_and_moves_nothing_else(tmp_path):
    """dyad.ink main, 2026-10-06: full re-routes traded one set of
    leftover nets for another. Routing only the named nets against held
    copper closed them in one pass, by hand. route --net does it."""
    import shutil

    from kforge.board import route, unroute
    from kforge.kicad import drc_json

    ex = Path(__file__).parent.parent / "examples" / "qwiic-power"
    for suffix in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(ex / f"qwiic-power{suffix}", tmp_path / f"b{suffix}")
    pcb = tmp_path / "b.kicad_pcb"
    unroute(pcb, nets=["SDA", "SCL"])

    def copper(net_is):
        d = load_pcb(pcb)
        tracks = sorted(
            (t.start_x_mm, t.start_y_mm, t.end_x_mm, t.end_y_mm, t.layer, t.net, t.width_mm)
            for t in d.tracks if net_is(t.net)
        )  # fmt: skip
        vias = sorted((v.x_mm, v.y_mm, v.net) for v in d.vias if net_is(v.net))
        return tracks, vias

    def open_on(net):
        return [
            v for v in drc_json(pcb).get("unconnected_items", [])
            if any(f"[{net}]" in i["description"] for i in v["items"])
        ]  # fmt: skip

    others = copper(lambda n: n != "SDA")
    scl_open = len(open_on("SCL"))
    assert scl_open
    locked = sum(1 for _ in re.finditer(r"\(locked yes\)", pcb.read_text()))
    assert open_on("SDA")

    report = route(pcb, jar=FREEROUTING, passes=10, nets=["SDA"])
    assert "not kept: the router's copper on SCL" in report.log

    assert report.tracks > 0
    assert open_on("SDA") == []
    # SCL is unrouted too, and was not asked for: it is left as it was.
    assert len(open_on("SCL")) == scl_open
    assert copper(lambda n: n is not None and n != "SDA")[0] == [
        t for t in others[0] if t[5] is not None
    ]
    assert copper(lambda n: n != "SDA")[1] == others[1]
    # What was held for the router is let go again.
    assert sum(1 for _ in re.finditer(r"\(locked yes\)", pcb.read_text())) == locked
    assert [
        v for v in drc_json(pcb)["violations"]
        if v["type"] in ("clearance", "shorting_items")
    ] == []  # fmt: skip


@pytest.mark.kicad
def test_route_net_hands_the_router_every_other_nets_tracks_fixed(
    tmp_path, monkeypatch
):
    """route --net locks every other net's copper on the router's copy, so
    the router may not move it. Each of those tracks reaches the router
    fixed, also where KiCad joins it into one path with others."""
    import shutil

    ex = Path(__file__).parent.parent / "examples" / "qwiic-power"
    for suffix in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(ex / f"qwiic-power{suffix}", tmp_path / f"b{suffix}")
    pcb = tmp_path / "b.kicad_pcb"
    # A whole net is left alone, so SDA is opened first.
    from kforge.board import unroute

    unroute(pcb, nets=["SDA"])
    dsn = _router_input(tmp_path / "run", pcb, monkeypatch, nets=["SDA"])
    wiring = dsn[dsn.index("(wiring") :]
    kinds = re.findall(
        r"\(wire \(path [^()]*\)\(net ([^()]*)\)\(type (\w+)\)\)", wiring
    )
    assert kinds
    assert {k for n, k in kinds if n != "SDA"} == {"fix"}


@pytest.mark.kicad
def test_route_net_keeps_the_named_nets_locked_copper_and_reroutes_the_rest(
    tmp_path, monkeypatch
):
    """route --net took a named net's copper away locked or not, so a hand
    route someone had locked (MRBP's SCL and SDA) went with it. Locked
    copper stays where it is, fixed for the router; only the net's
    unlocked copper is taken away and routed again. To re-route locked
    copper, unlock it first."""
    import shutil

    from kforge.board import _run
    from kforge.board.edits import Lock, Remove, routed_items, to_json

    ex = Path(__file__).parent.parent / "examples" / "qwiic-power"
    for suffix in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(ex / f"qwiic-power{suffix}", tmp_path / f"b{suffix}")
    pcb = tmp_path / "b.kicad_pcb"
    sda = [i for i in routed_items(pcb) if i.net == "SDA" and i.kind == "segment"]
    assert len(sda) > 1
    # One SDA track locked, another taken away: a whole net is left alone.
    edits = [Lock((sda[0].uuid,)), Remove((sda[1].uuid,))]
    _run({"pcb": str(pcb), "edits": to_json(edits)}, "apply")
    dsn = _router_input(tmp_path / "run", pcb, monkeypatch, nets=["SDA"])
    wiring = dsn[dsn.index("(wiring") :]
    kinds = re.findall(
        r"\(wire \(path [^()]*\)\(net ([^()]*)\)\(type (\w+)\)\)", wiring
    )
    assert [k for n, k in kinds if n == "SDA"] == ["fix"]


def test_route_net_leaves_a_net_with_nothing_unconnected_alone(tmp_path, monkeypatch):
    """route --net handed a net that was already whole to the router all
    the same: on MRBP it took SDA's unlocked stubs away and left R8's pad
    open. A named net with nothing unconnected (kforge's own connectivity)
    is left as it is and named; when every named net is, nothing runs."""
    import shutil

    from kforge.board import route

    ex = Path(__file__).parent.parent / "examples" / "qwiic-power"
    for suffix in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(ex / f"qwiic-power{suffix}", tmp_path / f"b{suffix}")
    pcb = tmp_path / "b.kicad_pcb"
    ran = tmp_path / "ran"
    java = _fake_java(tmp_path, f'touch "{ran}"; exit 1')
    monkeypatch.setenv("KFORGE_JAVA", str(java))
    jar = tmp_path / "freerouting.jar"
    jar.write_bytes(b"")
    before = pcb.read_bytes()
    report = route(pcb, jar=jar, nets=["SDA", "SCL"])
    assert report.complete == ["SDA", "SCL"]
    assert not ran.exists()
    assert pcb.read_bytes() == before


@pytest.mark.kicad
def test_route_net_routes_the_named_net_that_is_open_and_holds_the_whole_one(
    tmp_path, monkeypatch
):
    """Of two named nets, the one with nothing unconnected is held like
    any other net; the open one is routed."""
    import shutil

    from kforge.board import unroute

    ex = Path(__file__).parent.parent / "examples" / "qwiic-power"
    for suffix in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(ex / f"qwiic-power{suffix}", tmp_path / f"b{suffix}")
    pcb = tmp_path / "b.kicad_pcb"
    unroute(pcb, nets=["SCL"])
    dsn = _router_input(tmp_path / "run", pcb, monkeypatch, nets=["SDA", "SCL"])
    wiring = dsn[dsn.index("(wiring") :]
    kinds = re.findall(
        r"\(wire \(path [^()]*\)\(net ([^()]*)\)\(type (\w+)\)\)", wiring
    )
    assert {k for n, k in kinds if n == "SDA"} == {"fix"}
    assert [k for n, k in kinds if n == "SCL"] == []


@pytest.mark.kicad
def test_route_net_leaves_the_outer_pours_out_of_the_routers_copy(
    tmp_path, monkeypatch
):
    """Filled outer pours left a re-route of two nets no room (dyad.ink
    main, 2026-10-03). They refill round the new tracks afterwards."""
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE, zones={"GND": "F.Cu"})
    texts = {}
    for name, nets in (("all", []), ("one", ["/OUT"])):
        texts[name] = _router_input(tmp_path / name, pcb, monkeypatch, nets=nets)
    assert "(plane GND" in texts["all"]
    assert "(plane GND" not in texts["one"]
    assert "kforge:plane:GND" in pcb.read_text()  # the board keeps it


@pytest.mark.kicad
def test_parts_with_no_placement_are_parked_off_the_board_apart(tmp_path):
    """MRBP v3, 2026-10-15: after a sync with anchors only, every unplaced
    passive sat on one spot, the frame's corner. KiCad's DRC caps its
    findings per type (about 500 clearance, 200 courtyard), so the pile
    hid the anchors' own overlaps. New parts with no placement are parked
    below the outline, in rows, none on another."""
    pcb = tmp_path / "small.kicad_pcb"
    report = sync(
        SMALL, pcb, outline=OUTLINE, placements={"U1": (20.0, 15.0, 0.0, "F")}
    )
    d = load_pcb(pcb)
    parked = sorted(set(report.added) - {"U1"})
    assert parked and report.parked == parked
    boxes = []
    for ref in parked:
        p = d.parts[ref]
        xs = [p.x_mm + land.x_mm for land in p.lands]
        ys = [p.y_mm + land.y_mm for land in p.lands]
        boxes.append((min(xs), min(ys), max(xs), max(ys)))
    u1 = d.parts["U1"]
    # Below the board: further down the page than anything placed on it.
    assert all(b[1] > u1.y_mm + 5 for b in boxes)
    # And apart: no two parked parts at one spot.
    assert len(
        {(round(d.parts[r].x_mm, 1), round(d.parts[r].y_mm, 1)) for r in parked}
    ) == len(parked)


@pytest.mark.kicad
def test_a_part_already_on_the_board_is_not_parked(tmp_path):
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, outline=OUTLINE, placements={"R1": (10.0, 25.0, 0.0, "F")})
    again = sync(SMALL, pcb, outline=OUTLINE)
    assert again.parked == []


def test_pours_file_reads_each_pour_table(tmp_path):
    from kforge.cli import _read_pours

    path = tmp_path / "pours.toml"
    path.write_text(
        '[[pour]]\nnet = "VBAT"\nlayers = ["F.Cu"]\noutline = [[0, 0], [4, 0], [4, 2]]\n'
        '[[pour]]\nnet = "SYS"\nlayers = ["F.Cu", "B.Cu"]\noutline = [[5, 5], [6, 5], [6, 6]]\n'
    )
    assert [(p["net"], p["layers"]) for p in _read_pours([path])] == [
        ("VBAT", ["F.Cu"]),
        ("SYS", ["F.Cu", "B.Cu"]),
    ]
    path.write_text('[[pour]]\nnet = "VBAT"\n')
    with pytest.raises(ForgeError, match="layers, outline"):
        _read_pours([path])


@pytest.mark.kicad
def test_no_model_leaves_that_parts_3d_model_out_and_keeps_the_rest(tmp_path):
    """KiCad 10.0.9's own HRO USB-C footprint names a model its 3D library
    does not ship: the board must be able to leave it out, sync after sync."""
    pcb = tmp_path / "small.kicad_pcb"
    sync(SMALL, pcb, no_model=["R1"])
    parts = load_pcb(pcb).parts
    assert parts["R1"].models == ()
    assert all(p.models for ref, p in parts.items() if ref != "R1")
    sync(SMALL, pcb, no_model=["R1"])
    assert load_pcb(pcb).parts["R1"].models == ()


def test_no_model_refuses_a_part_the_netlist_does_not_have(tmp_path):
    with pytest.raises(ForgeError, match=r"--no-model names .*R99"):
        sync(SMALL, tmp_path / "small.kicad_pcb", no_model=["R99"])


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_refill_zones_fills_the_board_on_disk_and_keeps_its_project(tmp_path):
    """kicad-cli fills the pours and saves the board, and leaves the
    .kicad_pro as it found it: pcbnew's save rewrote it."""
    from kforge.board import kicad_python
    from kforge.kicad import refill_zones

    pcb = tmp_path / "small.kicad_pcb"
    sync(
        SMALL, pcb, outline=OUTLINE, layer_map={"OUTLINE": "Edge.Cuts"},
        copper_layers=4, zones={"GND": "In1.Cu"}, power_layers=["In1.Cu"],
    )  # fmt: skip
    script = tmp_path / "unfill.py"
    script.write_text(
        "import os, pcbnew\n"
        f"b = pcbnew.LoadBoard({str(pcb)!r})\n"
        "for z in b.Zones():\n    z.UnFill()\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\nos._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    assert not any(z.is_filled for z in load_pcb(pcb).zone_outlines)
    pro = pcb.with_suffix(".kicad_pro")
    before = pro.read_bytes()
    refill_zones(pcb)
    assert all(z.is_filled for z in load_pcb(pcb).zone_outlines if z.net == "GND")
    assert pro.read_bytes() == before


def _bridge_at(x_mm: float, y_mm: float) -> dict:
    return {
        "violations": [
            {
                "type": "solder_mask_bridge",
                "items": [{"description": "Via [GND]", "pos": {"x": x_mm, "y": y_mm}}],
            }
        ]
    }


def test_a_stitched_via_that_bridges_solder_mask_is_taken_out(tmp_path, monkeypatch):
    """IDEN45's timer board's 5 mm class via opened a mask bridge that the
    board kept: a solder_mask_bridge on an added item takes it out, as a
    spacing finding does."""
    from kforge.board import _Before, _checked
    from kforge.board.connection_width import Found

    pcb = tmp_path / "b.kicad_pcb"
    monkeypatch.setattr("kforge.kicad.drc_json", lambda *a, **k: _bridge_at(10, 20))
    removed = []
    monkeypatch.setattr("kforge.board._remove", lambda p, g, **k: removed.extend(g))
    group = {"label": "GND island", "via": [10_000_000, 20_000_000], "track": None}
    result = {"vias": 1, "tracks": 0, "unplaced": [], "added": [group]}
    report = _checked(pcb, result, _Before(set(), Found([], set()), set(), {}))
    assert removed == [group]
    assert (report.vias, report.unplaced) == (0, ["GND island (DRC)"])


def test_a_mask_bridge_already_on_the_board_is_not_stitch_s(tmp_path, monkeypatch):
    from kforge.board import _Before, _checked, _checked_spots
    from kforge.board.connection_width import Found

    pcb = tmp_path / "b.kicad_pcb"
    monkeypatch.setattr("kforge.kicad.drc_json", lambda *a, **k: _bridge_at(10, 20))
    removed = []
    monkeypatch.setattr("kforge.board._remove", lambda p, g, **k: removed.extend(g))
    before = _Before(_checked_spots(pcb), Found([], set()), set(), {})
    group = {"label": "GND island", "via": [10_000_000, 20_000_000], "track": None}
    result = {"vias": 1, "tracks": 0, "unplaced": [], "added": [group]}
    assert _checked(pcb, result, before).vias == 1 and removed == []
