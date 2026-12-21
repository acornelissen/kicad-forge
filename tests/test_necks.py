"""kforge.model.necks: KiCad's connection-width neck search, ported so a
finding can say where it is. Coordinates in nm."""

from __future__ import annotations

import pytest

from kforge.model.necks import find_necks, neck_pairs

MM = 1_000_000
LIMIT = 88_000  # a 0.1 mm rule less KiCad's epsilon, as PCB-DRC asks


def _dumbbell(bridge_mm: float) -> list[tuple[int, int]]:
    """Two 2 mm squares joined by a 1 mm-long bridge `bridge_mm` wide."""
    h = round(bridge_mm * MM / 2)
    return [
        (0, 0), (2 * MM, 0), (2 * MM, MM - h), (3 * MM, MM - h), (3 * MM, 0),
        (5 * MM, 0), (5 * MM, 2 * MM), (3 * MM, 2 * MM), (3 * MM, MM + h),
        (2 * MM, MM + h), (2 * MM, 2 * MM), (0, 2 * MM),
    ]  # fmt: skip


def test_a_bridge_narrower_than_the_limit_is_a_neck_and_says_where():
    (neck,) = find_necks(_dumbbell(0.05), LIMIT)
    assert neck.width == pytest.approx(0.05 * MM)
    x, y = neck.at
    assert 2 * MM <= x <= 3 * MM and y == pytest.approx(MM)


def test_a_bridge_wider_than_the_limit_is_not():
    assert find_necks(_dumbbell(0.2), LIMIT) == []


def test_a_thin_tip_is_not_a_neck():
    """A sliver with nothing substantial beyond it narrows below the limit
    without joining anything; KiCad does not flag it, nor does this."""
    tip = [(0, 0), (2 * MM, 0), (2 * MM, 2 * MM), (0, 2 * MM),
           (0, MM + 25_000), (-MM, MM), (0, MM - 25_000)]  # fmt: skip
    assert find_necks(tip, LIMIT) == []


def test_either_winding_finds_the_same_neck():
    forward = find_necks(_dumbbell(0.05), LIMIT)
    backward = find_necks(list(reversed(_dumbbell(0.05))), LIMIT)
    assert [n.width for n in forward] == [n.width for n in backward]


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_board_necks_finds_a_neck_in_a_real_zone_fill(tmp_path):
    """The copper mode reads a zone's fill through pcbnew as KiCad's DRC
    does, and the search finds the dumbbell's bridge on it."""
    import subprocess

    from kforge.board import board_necks, kicad_python

    pcb = tmp_path / "n.kicad_pcb"
    pts = ", ".join(f"({x}, {y})" for x, y in _dumbbell(0.05))
    script = tmp_path / "make.py"
    script.write_text(
        "import pcbnew, os\n"
        "b = pcbnew.BOARD()\n"
        "net = pcbnew.NETINFO_ITEM(b, 'GND')\n"
        "b.Add(net)\n"
        "z = pcbnew.ZONE(b)\n"
        "z.SetLayer(pcbnew.F_Cu)\n"
        "z.SetNet(net)\n"
        "o = z.Outline()\n"
        "o.NewOutline()\n"
        f"for x, y in [{pts}]:\n"
        "    o.Append(x + 10000000, y + 10000000)\n"
        "fill = pcbnew.SHAPE_POLY_SET(o)\n"
        "z.SetFilledPolysList(pcbnew.F_Cu, fill)\n"
        "z.SetIsFilled(True)\n"
        "b.Add(z)\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)

    (neck,) = board_necks(pcb, [("GND", "F.Cu", 0.1)])[("GND", "F.Cu")]
    assert neck.width == pytest.approx(0.05 * MM, abs=1000)
    assert neck.at[1] == pytest.approx(11 * MM, abs=1000)
    assert board_necks(pcb, [("GND", "F.Cu", 0.04)])[("GND", "F.Cu")] == []


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_board_necks_counts_a_footprint_s_own_zone(tmp_path):
    """KiCad's check merges footprint zones with the board's own
    (m_DRCCopperZones): one that covers the bridge leaves no neck."""
    import subprocess

    from kforge.board import board_necks, kicad_python

    pcb = tmp_path / "n.kicad_pcb"
    pts = ", ".join(f"({x}, {y})" for x, y in _dumbbell(0.05))
    patch = [(2 * MM, 0), (3 * MM, 0), (3 * MM, 2 * MM), (2 * MM, 2 * MM)]
    script = tmp_path / "make.py"
    script.write_text(
        "import pcbnew, os\n"
        "b = pcbnew.BOARD()\n"
        "net = pcbnew.NETINFO_ITEM(b, 'GND')\n"
        "b.Add(net)\n"
        "def zone(parent, pts):\n"
        "    z = pcbnew.ZONE(parent)\n"
        "    z.SetLayer(pcbnew.F_Cu)\n"
        "    z.SetNet(net)\n"
        "    o = z.Outline()\n"
        "    o.NewOutline()\n"
        "    for x, y in pts:\n"
        "        o.Append(x + 10000000, y + 10000000)\n"
        "    z.SetFilledPolysList(pcbnew.F_Cu, pcbnew.SHAPE_POLY_SET(o))\n"
        "    z.SetIsFilled(True)\n"
        "    return z\n"
        f"b.Add(zone(b, [{pts}]))\n"
        "fp = pcbnew.FOOTPRINT(b)\n"
        "fp.SetReference('Z1')\n"
        "b.Add(fp)\n"
        f"fp.Add(zone(fp, {patch!r}))\n"
        f"pcbnew.SaveBoard({str(pcb)!r}, b)\n"
        "os._exit(0)\n"
    )
    subprocess.run([kicad_python(), str(script)], check=True, capture_output=True)
    assert "(footprint" in pcb.read_text() and pcb.read_text().count("(zone") == 2

    assert board_necks(pcb, [("GND", "F.Cu", 0.1)])[("GND", "F.Cu")] == []


def test_of_two_vertices_at_one_point_the_one_kicad_meets_first_is_paired():
    """Where a fracture puts two vertices at one point, both are as near as
    each other to a kink, and which one KiCad pairs it with decides whether
    the pair is kept: the first it meets walking its z-order list up from
    the kink, then down, keeping the first of equals (POLYGON_TEST::getKink,
    VERTEX::zSort). kforge took the first in its own grid's order and lost
    a neck KiCad reports (ICARUS rev A after a widen: 2 of 3)."""
    import json
    from pathlib import Path

    data = json.loads(
        (Path(__file__).parent / "fixtures/board/necks-twin.json").read_text()
    )
    limit = data["min_nm"] - 2 * (data["epsilon_nm"] + data["max_error_nm"] + 500)
    found = find_necks([tuple(p) for p in data["chain"]], limit)
    assert sorted(round(n.width / MM, 4) for n in found) == data["drc_widths_mm"]


def test_every_pair_the_search_could_report_holds_what_it_reports():
    """neck_pairs: where the outline starts decides which of a crowd of
    necks is reported; every pair any start could give is there, the
    ones reported among them."""
    import json
    from pathlib import Path

    data = json.loads(
        (Path(__file__).parent / "fixtures/board/necks-twin.json").read_text()
    )
    limit = data["min_nm"] - 2 * (data["epsilon_nm"] + data["max_error_nm"] + 500)
    chain = [tuple(p) for p in data["chain"]]
    pairs = {(n.a, n.b) for n in neck_pairs(chain, limit)}
    pairs |= {(b, a) for a, b in pairs}
    assert {(n.a, n.b) for n in find_necks(chain, limit)} <= pairs
    for k in range(0, len(chain), 37):
        turned = chain[k:] + chain[:k]
        assert {(n.a, n.b) for n in find_necks(turned, limit)} <= pairs
