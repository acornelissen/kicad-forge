"""PCB-CUTOUT: the board is cut away wherever a part's drawing says.

dyad.ink Rev B main's mid-mount USB-C had a plain notch where its drawing
asked for side and corner reliefs too, and every gate passed it.

The boards here are 30 x 20 mm with a notch cut into the top edge, and a
part U1 whose pads A1 and B1 frame its cut-out: the frame's origin is at
(15, 1) on the board, u along +x.
"""

from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.facts.bodies import read_body_fact
from kforge.gates.base import Context
from kforge.gates.pcb_cutout import PcbCutout
from kforge.model import Design, EdgeSegment, Land, Part

FACT = """manufacturer = "Acme"
mpn = "USB-MID"
height_above_mm = 3.2
height_below_mm = 1.0
source = "Acme USB-MID drawing, p.2"
verified_on = "2026-12-29"
cutout_frame = ["A1", "B1"]
cutout_land = {{ span_mm = 4.0, pads_mm = [[0.3, 0.8], [0.3, 0.8]] }}
{cutout}
"""

# A 10 x 5 notch, its top on the board's edge, and a 0.65 mm relief
# centred on each of its sides.
NOTCH = '[[cutout]]\nwhat = "notch"\nrect = [0.0, 1.5, 10.0, 5.0]\n'
RELIEFS = (
    '[[cutout]]\nwhat = "side relief"\ncircle = [-5.0, 1.5, 0.65]\n'
    '[[cutout]]\nwhat = "side relief"\ncircle = [5.0, 1.5, 0.65]\n'
)


def _outline(points):
    return tuple(
        EdgeSegment(*a, *b)
        for a, b in zip(points, points[1:] + points[:1], strict=True)
    )


def _notched(x0=10.0, x1=20.0, depth=5.0):
    """The board, with a notch from x0 to x1 and `depth` deep in its top."""
    return _outline(
        [(0, 0), (x0, 0), (x0, depth), (x1, depth), (x1, 0), (30, 0), (30, 20), (0, 20)]
    )


def _part(rotation=0.0, side="F", pads=(("A1", -2, 0), ("B1", 2, 0)), long=0.8):
    """U1 at (15, 1). Rotated, its pads turn with it: a board file stores a
    pad's angle as its footprint's plus its own."""
    lands = tuple(
        Land(n, x if side == "F" else -x, y, 0.3, long, "rect", pad_type="smd",
             net="VBUS", layers=(f"{side}.Cu",), rotation_deg=rotation)
        for n, x, y in pads
    )  # fmt: skip
    return Part(ref="U1", mpn="USB-MID", manufacturer="Acme", x_mm=15.0, y_mm=1.0,
                rotation_deg=rotation, side=side, lands=lands)  # fmt: skip


def _run(tmp_path, edges, cutout=NOTCH, part=None):
    facts = tmp_path / "kforge.facts" / "bodies"
    facts.mkdir(parents=True, exist_ok=True)
    (facts / "Acme__USB-MID.toml").write_text(FACT.format(cutout=cutout))
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    design = Design(
        source=Path("b.kicad_pcb"),
        kind="pcb",
        parts={"U1": part or _part()},
        edge_segments=edges,
    )
    ctx = Context(repo=tmp_path, pcb=tmp_path / "b.kicad_pcb")
    ctx._pcb_design = design
    return PcbCutout().run(ctx)


def test_a_notch_cut_to_the_drawing_passes(tmp_path):
    result = _run(tmp_path, _notched())
    assert result.status == "pass"
    assert "1 cut-out shape(s) of 1 part(s)" in result.evidence


def test_a_notch_narrower_than_the_drawing_fails(tmp_path):
    result = _run(tmp_path, _notched(10.3, 19.7))
    (f,) = result.findings
    assert f.key == "U1:cutout1"
    assert "its notch, 10 x 5 mm, and the board's edge runs through it" in f.detail
    assert result.notes == ["U1's cut-out: Acme USB-MID drawing, p.2"]
    assert f.at == ((15.0, 2.5),)


def test_a_plain_notch_fails_the_reliefs_it_left_out(tmp_path):
    """dyad.ink's notch: right width and depth, no reliefs."""
    result = _run(tmp_path, _notched(), NOTCH + RELIEFS)
    assert [f.key for f in result.findings] == ["U1:cutout2", "U1:cutout3"]
    assert "side relief, 0.65 mm circle" in result.findings[0].detail


def test_a_notch_wide_enough_for_its_reliefs_passes(tmp_path):
    # Larger than the cut-out is the designer's call, not a finding.
    assert _run(tmp_path, _notched(9.6, 20.4), NOTCH + RELIEFS).status == "pass"


def test_a_cut_out_with_no_notch_at_all_lies_on_the_board(tmp_path):
    whole = _outline([(0, 0), (30, 0), (30, 20), (0, 20)])
    # A small cut-out well inside the board: no edge crosses it.
    inner = '[[cutout]]\nwhat = "pocket"\nrect = [0.0, 6.0, 2.0, 2.0]\n'
    (f,) = _run(tmp_path, whole, inner).findings
    assert "it lies on the board, not cut out" in f.detail


def test_the_cut_out_turns_with_the_part(tmp_path):
    """Turned a quarter, A1 to B1 runs up the board and v runs along +x:
    the 10 x 5 notch lies 5 wide (x 14 to 19) and reaches y = 6."""
    turned = _part(rotation=90.0)
    assert _run(tmp_path, _notched(14.0, 19.0, depth=6.0), part=turned).status == "pass"
    assert _run(tmp_path, _notched(), part=turned).status == "fail"


def test_a_part_on_the_back_mirrors_its_cut_out(tmp_path):
    """Stored flipped, A1 lies right of B1, so u runs along -x; v still
    points into the board. One relief, at u = +5, shows which way."""
    one = NOTCH + '[[cutout]]\nwhat = "side relief"\ncircle = [5.0, 1.5, 0.65]\n'
    front = _run(tmp_path, _notched(), one).findings
    back = _run(tmp_path, _notched(), one, part=_part(side="B")).findings
    assert [f.at for f in front] == [((20.0, 2.5),)]
    assert [f.at for f in back] == [((10.0, 2.5),)]


def test_a_footprint_without_the_frames_pads_is_a_refusal(tmp_path):
    part = _part(pads=(("A1", -2, 0), ("B12", 2, 0)))
    result = _run(tmp_path, _notched(), part=part)
    (f,) = result.findings
    assert f.key == "unchecked:U1:cutout"
    assert "no pad(s) numbered 'B1'" in f.detail
    assert result.status == "fail"


def test_no_part_with_a_cut_out_is_na(tmp_path):
    other = Part(ref="U1", mpn="OTHER", manufacturer="Acme", lands=_part().lands)
    assert _run(tmp_path, _notched(), part=other).status == "na"


def test_a_board_with_no_outline_cannot_be_checked(tmp_path):
    result = _run(tmp_path, ())
    assert result.status == "fail"
    assert result.findings[0].key == "unchecked"


@pytest.mark.parametrize(
    "cutout, says",
    [
        ("[[cutout]]\nrect = [0, 0, 1]\n", "rect must be 4 numbers"),
        ("[[cutout]]\ncircle = [0, 0, 0]\n", "size must be more than 0"),
        (
            "[[cutout]]\nrect = [0, 0, 1, 1]\ncircle = [0, 0, 1]\n",
            "one of rect or circle",
        ),
        ("[[cutout]]\nsquare = [0, 0, 1]\n", "unknown key"),
    ],
)
def test_a_cut_out_that_cannot_be_read_is_refused(tmp_path, cutout, says):
    path = tmp_path / "Acme__USB-MID.toml"
    path.write_text(FACT.format(cutout=cutout))
    with pytest.raises(ForgeError, match=says):
        read_body_fact(path)


def test_a_cut_out_needs_two_different_pads(tmp_path):
    path = tmp_path / "Acme__USB-MID.toml"
    path.write_text(FACT.replace('["A1", "B1"]', '["A1", "A1"]').format(cutout=NOTCH))
    with pytest.raises(ForgeError, match="two different pads"):
        read_body_fact(path)


def test_a_land_drawn_differently_from_the_one_measured_is_a_refusal(tmp_path):
    """dyad.ink trimmed its USB-C's signal pads 0.10 mm to stand off the
    notch for JLCPCB's ordinary process; their centres moved, and a cut-out
    placed from them would have moved too."""
    result = _run(tmp_path, _notched(), part=_part(long=0.7))
    (f,) = result.findings
    assert f.key == "unchecked:U1:cutout"
    assert "drawn differently (4.000 mm apart, A1 0.300 x 0.700 mm" in f.detail
    assert "measured on (4.000 mm apart, A1 0.300 x 0.800 mm" in f.detail
    assert result.status == "fail"


def test_frame_pads_further_apart_are_drawn_differently(tmp_path):
    part = _part(pads=(("A1", -2.05, 0), ("B1", 2.05, 0)))
    assert (
        _run(tmp_path, _notched(), part=part).findings[0].key == "unchecked:U1:cutout"
    )


def test_a_cut_out_needs_the_land_it_was_measured_on(tmp_path):
    path = tmp_path / "Acme__USB-MID.toml"
    text = FACT.replace(
        "cutout_land = {{ span_mm = 4.0, pads_mm = [[0.3, 0.8], [0.3, 0.8]] }}\n", ""
    )
    path.write_text(text.format(cutout=NOTCH))
    with pytest.raises(ForgeError, match="cutout_frame needs cutout_land"):
        read_body_fact(path)
