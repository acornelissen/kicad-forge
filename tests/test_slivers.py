"""kforge.model.slivers: KiCad's copper-sliver vertex test, ported so the
finding can say where it is. Coordinates in nm, y down."""

from __future__ import annotations

import pytest

from kforge.model.slivers import find_slivers

MM = 1_000_000


def _spike(base_mm: float, height_mm: float = 2.0) -> list[tuple[int, int]]:
    """A 4 x 2 mm block with a spike `base_mm` wide at its foot rising
    `height_mm` from the middle of its far side."""
    h = round(base_mm * MM / 2)
    top = round((2 + height_mm) * MM)
    return [
        (0, 0), (4 * MM, 0), (4 * MM, 2 * MM), (2 * MM + h, 2 * MM),
        (2 * MM, top), (2 * MM - h, 2 * MM), (0, 2 * MM),
    ]  # fmt: skip


def test_a_spike_sharper_than_20_degrees_is_a_sliver_at_its_tip():
    # Wound as KiCad's Simplify leaves an outer outline; its test reads the
    # winding, so the other way round finds nothing, in KiCad as here.
    assert find_slivers(_spike(0.4)) == [(2 * MM, 4 * MM)]  # about 11 degrees


def test_a_spike_blunter_than_20_degrees_is_not():
    assert find_slivers(_spike(1.2)) == []  # about 33 degrees


def test_a_spike_no_wider_than_the_width_tolerance_at_its_foot_is_not():
    assert find_slivers(_spike(0.07, height_mm=0.5)) == []


def test_an_outline_of_five_points_or_fewer_is_not_looked_at():
    assert find_slivers([(0, 0), (4 * MM, 0), (2 * MM, 20 * MM)]) == []


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_board_slivers_finds_where_kicad_s_drc_reports_one(tmp_path):
    """A zone fill with an 11-degree spike: kicad-cli's DRC reports one
    copper_sliver on F.Cu with no position, and the port names the tip."""
    import subprocess

    from kforge.board import board_slivers, kicad_python
    from kforge.kicad import drc_json

    pcb = tmp_path / "s.kicad_pcb"
    pts = ", ".join(f"({x}, {y})" for x, y in _spike(0.4))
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

    report = drc_json(pcb)
    slivers = [v for v in report["violations"] if v["type"] == "copper_sliver"]
    assert [v["description"] for v in slivers] == ["Copper sliver (F.Cu)"]
    assert slivers[0]["items"] == []  # what the port is for

    assert board_slivers(pcb, ["F.Cu"]) == {"F.Cu": [(12.0, 14.0)]}
