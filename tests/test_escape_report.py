"""kforge board escape-report: via sites round each fine-pitch part against
the nets that need one. ICARUS Rev B's nRF had about one for each of its
32 nets and never routed on standard vias."""

import json

from kforge.cli import main
from kforge.model.escape import NetClass, escape_supply
from kforge.model.from_pcb import load_pcb

_EDGE = '  (gr_rect (start 0 0) (end 30 30) (layer "Edge.Cuts"))\n'
_VIA = NetClass(track_mm=0.2, clearance_mm=0.2, via_mm=0.6)


def _row(pitch=0.4):
    """U1: eight pads in a row at (15, 15). Pads 1-6 are on nets that also
    reach R1-R6 at the board's edge; pad 7 is GND, which a zone pours; pad
    8's net has no other pad."""
    pads = "".join(
        f'    (pad "{n}" smd rect (at {(n - 4.5) * pitch:.3f} 0) (size 0.2 0.6)'
        f' (layers "F.Cu") (net "{net}"))\n'
        for n, net in enumerate(["S1", "S2", "S3", "S4", "S5", "S6", "GND", "LONE"], 1)
    )
    others = "".join(
        f'  (footprint "lib:R" (layer "F.Cu") (at {3 + 4 * n} 2)\n'
        f'    (property "Reference" "R{n}")\n'
        f'    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net "S{n}")))\n'
        for n in range(1, 7)
    )
    return (
        '  (footprint "lib:Row" (layer "F.Cu") (at 15 15)\n'
        '    (property "Reference" "U1")\n'
        '    (fp_rect (start -2 -0.6) (end 2 0.6) (layer "F.CrtYd"))\n'
        + pads
        + "  )\n"
        + others
        + '  (footprint "lib:R" (layer "F.Cu") (at 28 28)\n'
        '    (property "Reference" "R7")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.5 0.5) (layers "F.Cu") (net "GND")))\n'
    )


def _gnd_zone(filled):
    fill = (
        '    (filled_polygon (layer "B.Cu")\n'
        "      (pts (xy 1 1) (xy 29 1) (xy 29 29) (xy 1 29)))\n"
        if filled
        else ""
    )
    return (
        '  (zone (net "GND") (layer "B.Cu")\n'
        "    (polygon (pts (xy 1 1) (xy 29 1) (xy 29 29) (xy 1 29)))\n" + fill + "  )\n"
    )


def _board(tmp_path, *items):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229)\n  (layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n'
        + _EDGE
        + "".join(items)
        + ")\n"
    )
    return pcb


def test_a_fine_pitch_part_counts_its_signal_nets_and_the_room_round_it(tmp_path):
    (row,) = escape_supply(
        load_pcb(_board(tmp_path, _row(), _gnd_zone(False))), _VIA, 0.0
    )
    assert row.ref == "U1" and round(row.pitch_mm, 6) == 0.4
    assert row.signal_nets == 6  # not the poured GND, not the one-pad net
    assert row.sites > 6 and row.in_use == 0


def test_copper_on_any_layer_takes_the_sites(tmp_path):
    """A through via clears every layer: a pour on the back leaves none."""
    (row,) = escape_supply(
        load_pcb(_board(tmp_path, _row(), _gnd_zone(True))), _VIA, 0.0
    )
    assert row.sites == 0


def test_a_coarser_pitch_is_not_counted(tmp_path):
    assert escape_supply(load_pcb(_board(tmp_path, _row(pitch=0.65))), _VIA, 0.0) == []


def test_the_command_prints_each_part_and_never_fails(tmp_path, capsys):
    pcb = _board(tmp_path, _row(), _gnd_zone(True))
    default = {"name": "Default", "clearance": 0.2, "via_diameter": 0.6}
    pcb.with_suffix(".kicad_pro").write_text(
        json.dumps({"net_settings": {"classes": [default]}})
    )
    assert main(["board", "escape-report", "--pcb", str(pcb)]) == 0
    out = capsys.readouterr().out
    assert "0.6 mm vias, 0.2 mm clearance" in out
    assert (
        "U1  0.40 mm pitch    6 signal nets    0 vias in use     0 free sites  0.0x"
        in out
    )
