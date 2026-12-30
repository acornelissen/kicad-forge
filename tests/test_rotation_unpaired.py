"""verify-rotation pairs pads by number, and a pad only one side numbers
used to be left out of the fit without a word. These tests hold it to
checking those pads by where they land, and to taking the land, not drawn
copper, where a footprint gives several pads one number.

Both parts are ICARUS Rev B's, with EasyEDA's pads as fetched on
2026-12-29 and rounded to 0.01 mm."""

import json
from dataclasses import replace
from pathlib import Path

from kforge.cli.rotation_verify import run_verify_rotation
from kforge.model import Design, Land, PadDrawing, Part
from tests.typing_helpers import must

COPPER = ("F.Cu", "F.Mask", "F.Paste")


def _land(number, x, y, w, h, layers=COPPER, pad_type="smd"):
    """A pad given y up, as EasyEDA's are; a front part's file is y down."""
    return Land(number=number, x_mm=x, y_mm=-y, size_x_mm=w, size_y_mm=h,
                shape="rect", layers=layers, pad_type=pad_type)  # fmt: skip


def _reply(pads):
    """An EasyEDA reply with these (number, x, y, w, h) pads, y up, in mm."""
    u = 1 / 0.254
    shape = [
        f"PAD~RECT~{x * u}~{-y * u}~{w * u}~{h * u}~1~~{n}~0" for n, x, y, w, h in pads
    ]
    text = json.dumps(
        {"success": True, "result": {"packageDetail": {"dataStr": {"shape": shape}}}}
    )
    return lambda url: text


def _verify(lands, pads, lcsc="C139802"):
    part = Part(ref="X1", lcsc=lcsc, footprint="icarus:X", x_mm=5.0, y_mm=5.0,
                rotation_deg=0.0, lands=tuple(lands))  # fmt: skip
    d = Design(source=Path("x"), kind="pcb", parts={"X1": part})
    return run_verify_rotation(d, "X1", fetch=_reply(pads))


# C139802, an Alps SKSL side switch: two terminals and two mounting tabs.
SWITCH = [("1", -0.85, 0.70, 0.70, 0.80), ("2", 0.85, 0.70, 0.70, 0.80),
          ("3", -2.35, -0.70, 0.75, 1.85), ("4", 2.35, -0.70, 0.75, 1.85)]  # fmt: skip


def _switch_lands(tab_y=-1.175, tabs=("", "")):
    return [_land("1", -0.85, -2.30, 0.70, 0.60), _land("2", 0.85, -2.30, 0.70, 0.60),
            _land(tabs[0], -2.325, tab_y, 0.75, 1.85),
            _land(tabs[1], 2.325, tab_y, 0.75, 1.85)]  # fmt: skip


def test_unnumbered_tabs_on_the_wrong_side_refuse_the_angle():
    """By number the terminals fit at 0 with no residual, and the button
    faces into the board. The tabs land nowhere at 0 and on their pads at
    180, where pads 1 and 2 change places."""
    r = _verify(_switch_lands(), SWITCH)
    assert r.match.correction_deg is None
    assert r.match.note.startswith("UNPAIRED PADS:")
    assert "180" in r.match.note
    assert "1 and 2" in r.match.note
    assert r.turned_deg == 180
    # A pad missing from one drawing is not proof the part does not fit.
    assert r.incompatible == ""


def test_unnumbered_tabs_that_land_keep_the_angle():
    r = _verify(_switch_lands(tab_y=-3.7), SWITCH)
    assert r.match.correction_deg == 0
    assert r.match.note == "ok"
    assert r.turned_deg is None


def test_tabs_under_other_numbers_are_checked_by_place_too():
    """KiCad's MP against EasyEDA's 3 and 4: the same tabs."""
    assert _verify(_switch_lands(-3.7, ("MP", "MP")), SWITCH).match.correction_deg == 0
    r = _verify(_switch_lands(tabs=("MP", "MP")), SWITCH)
    assert r.match.correction_deg is None


def test_tabs_that_land_at_no_angle_are_named():
    r = _verify(_switch_lands(tab_y=-6.0), SWITCH)
    assert r.match.correction_deg is None
    assert r.turned_deg is None
    assert "EasyEDA's pad 3" in r.match.note
    assert "(-2.35, -3.70)" in r.match.note  # where it lands on the footprint


def test_unnumbered_pads_on_both_sides_are_not_one_pad():
    """An empty number is no number: two tabs averaged to one point sit
    between the terminals and agree at any angle."""
    pads = [(n if n in "12" else "", *rest) for n, *rest in SWITCH]
    r = _verify(_switch_lands(), pads)
    assert r.match.correction_deg is None
    assert r.turned_deg == 180


def test_an_unnumbered_pad_without_paste_is_still_a_pad():
    """Sharing no number is not sharing a number: a tab left unpasted beside
    a pasted one is not copper drawn under its number."""
    lands = _switch_lands(tab_y=-3.7)
    lands[3] = _land("", 2.325, -3.7, 0.75, 1.85, ("F.Cu", "F.Mask"))
    assert _verify(lands, SWITCH).match.correction_deg == 0


def test_a_custom_tab_is_met_anywhere_on_its_copper():
    """dyad.ink's USB-C shell pads (C3020051) are custom pads on 5 um
    anchors, 0.02 mm from EasyEDA's centres: the anchor is not the pad. Here
    the anchor is at the tab's top left corner, and the pad on the right is
    turned a quarter, its long side drawn along its own x."""
    tall = ((0.0, 0.0), (0.75, 0.0), (0.75, 1.85), (0.0, 1.85), (0.0, 0.0))
    # Turned 90 degrees, the pad's own x points up the board.
    long = ((0.0, 0.0), (-1.85, 0.0), (-1.85, 0.75), (0.0, 0.75), (0.0, 0.0))

    def tab(x, outline, turn):
        anchor = _land("", x, -3.7 + 0.925, 0.005, 0.005)
        drawn = (PadDrawing(outline, 0.0, True),)
        return replace(anchor, shape="custom", rotation_deg=turn, drawn=drawn)

    lands = _switch_lands()[:2]
    lands += [tab(-2.35 - 0.375, tall, 0.0), tab(2.35 - 0.375, long, 90.0)]
    assert _verify(lands, SWITCH).match.correction_deg == 0


# C17531353, a Johanson chip antenna: four lands, and copper drawn as pads
# of the same numbers for the antenna's strip.
ANTENNA = [("1", 0.25, 0.20, 0.25, 0.20), ("2", -0.25, 0.20, 0.25, 0.20),
           ("3", -0.25, -0.20, 0.25, 0.20), ("4", 0.25, -0.20, 0.25, 0.20)]  # fmt: skip


def test_drawn_copper_with_a_lands_number_is_not_the_land():
    bare = ("F.Cu",)
    lands = [
        _land("1", 0.30, 0.175, 0.30, 0.25), _land("1", 0.60, 1.15, 0.2, 0.2, bare),
        _land("2", -0.30, 0.175, 0.30, 0.25), _land("2", -0.2043, 1.1, 0.2, 0.2, bare),
        _land("3", -0.30, -0.175, 0.30, 0.25), _land("3", -0.2582, -3.3, 0.2, 0.2, bare),
        _land("4", 0.30, -0.175, 0.30, 0.25),
    ]  # fmt: skip
    r = _verify(lands, ANTENNA, "C17531353")
    assert r.match.correction_deg == 0
    assert must(r.match.residual_mm) < 0.06
    assert abs(r.origin[0]) < 0.001 and abs(r.origin[1]) < 0.001
    # The recorded pads still name the drawing whole.
    assert len(r.pads) == len(lands)


BOARD = """(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal) (2 "B.Cu" signal))
  (footprint "icarus:SW" (layer "F.Cu") (at 10 10 0)
    (property "Reference" "SW1") (property "LCSC" "C139802")
    (pad "1" smd rect (at -0.85 2.3) (size 0.7 0.6) (layers "F.Cu" "F.Paste"))
    (pad "2" smd rect (at 0.85 2.3) (size 0.7 0.6) (layers "F.Cu" "F.Paste"))
    (pad "" smd rect (at -2.325 1.175) (size 0.75 1.85) (layers "F.Cu" "F.Paste"))
    (pad "" smd rect (at 2.325 1.175) (size 0.75 1.85) (layers "F.Cu" "F.Paste"))))
"""


def test_the_command_records_nothing_and_says_which_angle_lands(
    tmp_path, monkeypatch, capsys
):
    from kforge.cli import main

    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    (tmp_path / "kforge.facts").mkdir()
    monkeypatch.setattr("kforge.source.easyeda._curl_fetch", _reply(SWITCH))
    args = ["facts", "verify-rotation", "SW1", "--repo", str(tmp_path)]
    args += ["--pcb", str(tmp_path / "b.kicad_pcb")]
    assert main([*args, "--record"]) == 2
    out = capsys.readouterr().out
    assert "INCONCLUSIVE: UNPAIRED PADS" in out and "not recorded" in out
    assert not list((tmp_path / "kforge.facts").rglob("*.toml"))

    record = ["facts", "add-rotation", "C139802", "--rotation", "180"]
    record += ["--measured-by", "by hand", "--residual", "0.28"]
    record += ["--footprint", "icarus:SW", "--repo", str(tmp_path)]
    assert main(record) == 0
    assert main(args) == 2
    assert "(180) is the angle at which every pad lands" in capsys.readouterr().out
