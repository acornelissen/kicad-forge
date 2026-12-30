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


def _reply(pads, holes=()):
    """An EasyEDA reply with these (number, x, y, w, h) pads and (x, y, r)
    holes, y up, in mm."""
    u = 1 / 0.254
    shape = [
        f"PAD~RECT~{x * u}~{-y * u}~{w * u}~{h * u}~1~~{n}~0" for n, x, y, w, h in pads
    ]
    shape += [f"HOLE~{x * u}~{-y * u}~{r * u}~gge1~0" for x, y, r in holes]
    text = json.dumps(
        {"success": True, "result": {"packageDetail": {"dataStr": {"shape": shape}}}}
    )
    return lambda url: text


def _verify(lands, pads, lcsc="C139802", holes=()):
    part = Part(ref="X1", lcsc=lcsc, footprint="icarus:X", x_mm=5.0, y_mm=5.0,
                rotation_deg=0.0, lands=tuple(lands))  # fmt: skip
    d = Design(source=Path("x"), kind="pcb", parts={"X1": part})
    return run_verify_rotation(d, "X1", fetch=_reply(pads, holes))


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


# C49234237, a Cherry MX switch: two pins and a post. EasyEDA numbers the
# pins the other way round from KiCad and draws the post alone; KiCad's
# footprint has the two plate-mount pegs' holes as well.
MX = [("1", -3.17, -1.27, 1.8, 1.8), ("2", 3.17, 1.27, 1.8, 1.8)]
FP_MX = "Button_Switch_Keyboard:SW_Cherry_MX_1.00u_PCB"
MX_POST = ((0.63, -3.81, 2.0),)


def _mx_lands(*holes, numbers=("1", "2")):
    pins = [_land(numbers[0], 0, 0, 2.2, 2.2, ("*.Cu", "*.Mask"), "thru_hole"),
            _land(numbers[1], -6.35, -2.54, 2.2, 2.2, ("*.Cu", "*.Mask"), "thru_hole")]  # fmt: skip
    return pins + [_land("", x, y, d, d, ("*.Cu", "*.Mask"), "np_thru_hole")
                   for x, y, d in holes]  # fmt: skip


MX_HOLES = ((-2.54, -5.08, 4.0), (-7.62, -5.08, 1.7), (2.54, -5.08, 1.7))


def test_a_post_with_no_hole_under_it_refuses_the_angle():
    """The shipped fact said 180: the pins fit there by number within 0.005
    mm, and the post stands on solid board."""
    r = _verify(_mx_lands(*MX_HOLES), MX, "C49234237", MX_POST)
    assert r.match.correction_deg is None
    assert r.turned_deg == 0
    assert "EasyEDA's hole at (-3.8" in r.match.note
    assert "1 and 2" in r.match.note


def test_the_shipped_fact_puts_the_post_in_its_hole():
    """It said 180 from 0.1 to 0.9.0, measured by the pin numbers alone."""
    from kforge.facts import load_rotations

    fact = must(load_rotations(None).on("C49234237", FP_MX))
    assert fact.rotation == 0
    # The post, from EasyEDA's origin, turned 0 and moved with it.
    x = must(fact.origin_dx_mm) + MX_POST[0][0]
    y = must(fact.origin_dy_mm) + MX_POST[0][1]
    assert any(abs(x - hx) < 0.01 and abs(y - hy) < 0.01 for hx, hy, _ in MX_HOLES)


def test_a_post_that_meets_its_hole_keeps_the_angle_whatever_else_is_drilled():
    lands = _mx_lands(*MX_HOLES, numbers=("2", "1"))
    assert _verify(lands, MX, "C49234237", MX_POST).match.correction_deg == 0


def test_holes_only_one_side_draws_say_nothing():
    """Many libraries leave pegs out: no hole at all is no evidence."""
    assert _verify(_mx_lands(), MX, "C1", MX_POST).match.correction_deg == 180
    assert _verify(_mx_lands(*MX_HOLES), MX, "C1").match.correction_deg == 180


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


def test_the_shipped_tactile_switch_lands_all_four_pads():
    """C221676. EasyEDA numbers its pads 1 to 4 and KiCad's KMR2 footprint
    has 1 and 2 twice each. Paired by number, two pads fitted midway
    between KiCad's, and the origin came out 2.05 mm from the centre."""
    from kforge.facts import load_rotations

    footprint = "Button_Switch_SMD:SW_Push_1P1T_NO_CK_KMR2"
    fact = must(load_rotations(None).on("C221676", footprint))
    assert fact.rotation == 0
    kicad = {(x, y) for _, x, y in must(fact.pads)}
    dx, dy = must(fact.origin_dx_mm), must(fact.origin_dy_mm)
    easyeda = [(2.05, 0.8), (2.05, -0.8), (-2.05, 0.8), (-2.05, -0.8)]
    assert {(round(x + dx, 2), round(y + dy, 2)) for x, y in easyeda} == kicad
