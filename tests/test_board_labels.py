"""kforge board labels, decided by kforge with no KiCad (kforge.board.label_plan
and kforge.board.stroke_font).

Expected values are what KiCad 10.0.9's pcbnew gave for the same input
through the SWIG labels step this planner replaced, or its own geometry
(EDA_TEXT::GetTextBox, GetEffectiveShape, SHAPE::Collide) asked directly.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board import label_plan as lp
from kforge.board import stroke_font as font
from kforge.board.label_plan import plan_labels

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "qwiic-power"


def _example(tmp_path: Path) -> Path:
    for f in EXAMPLE.glob("qwiic-power.kicad_*"):
        shutil.copy(f, tmp_path / f.name)
    return tmp_path / "qwiic-power.kicad_pcb"


# Where pcbnew's labels step put each label on the example board (the
# board it saved and the one kforge's plan gives are the same bytes).
EXAMPLE_LABELS = [
    ("J1", "F.SilkS", (23220000, 22656750), 0.0),
    ("J2", "F.SilkS", (33942857, 34500000), 0.0),
    ("J3", "F.SilkS", (40500000, 27803250), 0.0),
    ("U1", "F.SilkS", (35850000, 28912500), 0.0),
    ("D1", "F.SilkS", (29443810, 21630000), 0.0),
    ("C1", "F.SilkS", (34513250, 31590000), 90.0),
    ("C2", "F.SilkS", (35696190, 26930000), 0.0),
    ("R1", "F.SilkS", (28800000, 24136750), 0.0),
    ("R2", "F.SilkS", (28820000, 32423250), 0.0),
    ("R3", "F.Fab", (33750000, 24000000), 0.0),
    ("FID1", "F.SilkS", (30000000, 36373250), 0.0),
    ("FID2", "F.Fab", (31200000, 24000000), 0.0),
    ("FID3", "F.Fab", (38500000, 29000000), 0.0),
]


def test_the_example_is_labelled_where_pcbnew_labelled_it():
    plan = plan_labels(EXAMPLE / "qwiic-power.kicad_pcb")
    got = [(p.ref, p.layer, p.at, p.angle) for p in plan.labels]
    assert got == EXAMPLE_LABELS
    assert plan.placed == 10 and plan.fab == ["FID2", "FID3", "R3"]


def test_a_kicad_11_board_is_labelled_as_the_kicad_10_board(tmp_path):
    """KiCad 11 places a footprint with (transform (translate) (rotate))
    where KiCad 10 wrote (at X Y R). Read as (at), every part sat at the
    origin and every label went somewhere else."""
    pcb = _example(tmp_path)
    text = pcb.read_text()
    head, *parts = text.split("\n\t(footprint ")
    # A footprint's own (at) is the first one two tabs in.
    parts = [
        re.sub(
            r"\n\t\t\(at ([-\d.]+) ([-\d.]+)(?: ([-\d.]+))?\)",
            lambda m: (
                f"\n\t\t(transform (translate {m[1]} {m[2]}) "
                f"(rotate {m[3] or 0}) (scale 1 1))"
            ),
            part,
            count=1,
        )
        for part in parts
    ]
    k11 = "\n\t(footprint ".join([head, *parts])
    assert k11.count("(transform") == text.count("(footprint ") == 13
    pcb.write_text(k11)
    assert plan_labels(pcb) == plan_labels(EXAMPLE / "qwiic-power.kicad_pcb")


# --- KiCad's stroke font, measured as KiCad measures it


def test_a_label_s_box_is_the_one_kicad_gives():
    """EDA_TEXT::GetTextBox of a centred label 1 mm high, 0.15 mm stroke."""
    size, pen = (1_000_000, 1_000_000), 150_000
    box = font.text_box("J1", (0, 0), size, pen, "center", "center")
    assert box == (-982143, -848250, 982143, 848250)
    assert font.text_box("U1", (0, 0), size, pen, "center", "center") == (
        -1125000, -848250, 1125000, 848250,
    )  # fmt: skip
    assert font.text_box("C1", (0, 0), size, pen, "center", "center") == (
        -1101190, -848250, 1101191, 848250,
    )  # fmt: skip


def test_a_mirrored_text_s_strokes_are_the_ones_kicad_draws():
    """A '+' on the back silkscreen, 1.2 mm, 0.18 mm stroke: pcbnew's
    GetEffectiveShape gave these two segments."""
    got = font.strokes(
        "+", (53960000, 27950000), (1200000, 1200000), 180000, 0.0, True,
        "center", "center",
    )  # fmt: skip
    assert got == [
        (54417142, 28038640, 53502857, 28038640),
        (53959999, 28495782, 53959999, 27581497),
    ]


# --- collisions, as SHAPE::Collide answers them


def test_an_unfilled_circle_collides_only_by_its_ring():
    """A 0.1 mm silkscreen circle, 0.1 mm wide, against a label 2 mm square
    at 0.15 mm: wholly inside the label it does not collide (KiCad measures
    an arc to the label's sides), and at exactly the clearance it does not
    either. Filled, inside, it does."""
    ring = lp._effective(
        (("circle", (5000000, 5000000), (5100000, 5000000)), 100000, False)
    )
    disc = lp._effective(
        (("circle", (5000000, 5000000), (5100000, 5000000)), 100000, True)
    )

    def hits(shapes, box):
        return any(lp.collides(s, box, 150000) for s in shapes)

    assert not hits(ring, (4000000, 4000000, 6000000, 6000000))
    assert not hits(ring, (5300000, 4000000, 7300000, 6000000))
    assert hits(ring, (5299999, 4000000, 7299999, 6000000))
    assert hits(disc, (4000000, 4000000, 6000000, 6000000))


def test_an_arc_at_exactly_the_clearance_is_clear():
    """The top of a buzzer's silkscreen arc on IDEN45's timer board, 0.12 mm
    wide, sat exactly 0.15 mm under the spot pcbnew gave the label. Measured
    in floating point it collided, and the label went elsewhere. KiCad's
    rounding also leaves it clear a nanometre nearer."""
    s, m, e = (118000001, 37550000), (119500000, 37376569), (121000000, 37550000)
    arc = ("arc", (119500000, 43950000), s, m, e, 120000)
    box = (117922619, 35470069, 121077381, 37166569)

    def at(dy):
        return lp.collides(arc, (box[0], box[1] + dy, box[2], box[3] + dy), 150000)

    assert [at(dy) for dy in (-1, 0, 1, 2, 10)] == [False, False, False, True, True]


# --- small boards


_HEAD = (
    '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
    '  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (5 "F.SilkS" user)'
    ' (7 "B.SilkS" user) (25 "Edge.Cuts" user) (31 "F.CrtYd" user)'
    ' (35 "F.Fab" user) (37 "B.Fab" user))\n'
    "  (setup (pad_to_mask_clearance 0))\n"
)
_EDGE = (
    '  (gr_rect (start {x0} 0) (end {x1} 20) (stroke (width 0.1)) (layer "Edge.Cuts")'
    ' (uuid "00000000-0000-0000-0000-00000000000{n}"))\n'
)
_PART = (
    '  (footprint "X" (layer "F.Cu") (at 10 10) (uuid "00000000-0000-0000-0000-000000000002")\n'
    '    (property "Reference" "{ref}" (at 0 -1.5 0) (layer "F.Fab")'
    ' (uuid "00000000-0000-0000-0000-000000000003")'
    " (effects (font {face}(size 1.27 1.27) (thickness 0.2))))\n"
    "{body}"
    '    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")'
    ' (uuid "00000000-0000-0000-0000-000000000004")))\n'
)


def _board(tmp_path, *, ref="R1", body="", face="", edges=((0, 20),)) -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    outline = "".join(
        _EDGE.format(x0=x0, x1=x1, n=i + 1) for i, (x0, x1) in enumerate(edges)
    )
    part = _PART.format(ref=ref, body=body, face=face)
    pcb.write_text(_HEAD + outline + part + ")\n")
    return pcb


def test_a_lone_part_s_label_goes_above_it(tmp_path):
    """pcbnew put it 1.4982 mm above the pad's centre, on the silkscreen."""
    (label,) = plan_labels(_board(tmp_path)).labels
    assert (label.ref, label.layer, label.at, label.angle) == (
        "R1", "F.SilkS", (10000000, 8501750), 0.0,
    )  # fmt: skip


def test_a_label_clears_its_own_part_s_silkscreen(tmp_path):
    """A small silkscreen circle above the pad: pcbnew moved the label up a
    step to clear it."""
    circle = (
        "    (fp_circle (center 0 -1.35) (end 0.1 -1.35) (stroke (width 0.1))"
        ' (layer "F.SilkS") (uuid "00000000-0000-0000-0000-000000000009"))\n'
    )
    (label,) = plan_labels(_board(tmp_path, body=circle)).labels
    assert (label.layer, label.at) == ("F.SilkS", (10000000, 7501750))


_POINTED = (
    _HEAD
    + '  (gr_rect (start 0 0) (end 20 20) (stroke (width 0.1)) (layer "Edge.Cuts")'
    ' (uuid "00000000-0000-0000-0000-000000000001"))\n'
    '  (footprint "X" (layer "F.Cu") {placed} (uuid "00000000-0000-0000-0000-000000000002")\n'
    '    (property "Reference" "R1" (at 0 -1.5 0) (layer "F.Fab")'
    ' (uuid "00000000-0000-0000-0000-000000000003")'
    " (effects (font (size 1.27 1.27) (thickness 0.2))))\n"
    '    (point (at {point}) (size 1.27) (layer "F.Fab"))\n'
    '    (pad "1" smd rect (at 0 0 90) (size 1 1) (layers "F.Cu")'
    ' (uuid "00000000-0000-0000-0000-000000000004")))\n'
    ")\n"
)


def test_a_reference_point_stretches_its_part_s_box(tmp_path):
    """FOOTPRINT::GetBoundingBox takes in a footprint's reference points
    (KiCad 10's PCB_POINT, which its library footprints carry on F.Fab), and
    a KiCad 10 board keeps them in board coordinates. pcbnew put the label
    below this part's box, not above its pad."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_POINTED.format(placed="(at 10 10 90)", point="1.5 0.3"))
    (label,) = plan_labels(pcb).labels
    assert (label.layer, label.at, label.angle) == ("F.SilkS", (5682500, 11498250), 0.0)


def test_a_kicad_11_board_keeps_its_points_in_the_footprint_s_frame(tmp_path):
    """KiCad 11 (file version 20260616 on) writes a footprint's points and
    zones relative to the footprint, as it writes its drawings."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        _POINTED.format(
            placed="(transform (translate 10 10) (rotate 90) (scale 1 1))",
            point="9.7 -8.5",
        ).replace("(version 20260206)", "(version 20261031)")
    )
    (label,) = plan_labels(pcb).labels
    assert (label.layer, label.at, label.angle) == ("F.SilkS", (5682500, 11498250), 0.0)


# --- what kforge cannot measure as KiCad does, it refuses


def test_a_reference_in_another_font_is_refused(tmp_path):
    pcb = _board(tmp_path, face='(face "Arial Narrow") ')
    with pytest.raises(
        ForgeError, match="R1: its reference is set in the font Arial Narrow"
    ):
        plan_labels(pcb)


def test_two_board_outlines_are_refused(tmp_path):
    pcb = _board(tmp_path, edges=((0, 20), (30, 50)))
    with pytest.raises(ForgeError, match="2 separate board outlines"):
        plan_labels(pcb)


def test_a_part_with_no_reference_is_refused(tmp_path):
    with pytest.raises(ForgeError, match="has no reference to label"):
        plan_labels(_board(tmp_path, ref=""))


@pytest.mark.parametrize("height", [0.0, 300.0])
def test_a_label_height_out_of_range_is_refused(tmp_path, height):
    with pytest.raises(ForgeError, match="between 0.001 and 250 mm"):
        plan_labels(_board(tmp_path), height_mm=height)


# --- the backend's work is checked


def test_labels_puts_the_board_back_when_the_labels_are_not_where_planned(
    tmp_path, monkeypatch
):
    """KiCad 11.0.0-rc1 drops a footprint text's angle when it is set
    through its API, so a label meant to stand on end came back lying down.
    labels reads the board the backend saved, and refuses rather than
    leave labels where the plan did not put them."""
    from kforge.board import backend, labels

    pcb = _board(tmp_path)
    before = pcb.read_bytes()

    class Ignores:
        """A backend that saves the board without changing a label."""

        name = "a backend"

        def run(self, plan, mode):
            Path(plan["pcb"]).write_bytes(before + b"\n")
            return {}

    monkeypatch.setattr(backend, "select", lambda: Ignores())
    with pytest.raises(ForgeError, match=r"1 labels \(R1\) not where kforge put them"):
        labels(pcb)
    assert pcb.read_bytes() == before


# --- on KiCad


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_labels_leaves_the_labelled_example_as_it_was(tmp_path):
    """The example's labels were put there by pcbnew's own labels step;
    kforge's plan, applied by pcbnew, writes the same bytes."""
    from kforge.board import labels

    pcb = _example(tmp_path)
    before = pcb.read_bytes()
    report = labels(pcb)
    assert (report.placed, report.fab) == (10, ["FID2", "FID3", "R3"])
    assert pcb.read_bytes() == before


def _rc1() -> bool:
    import subprocess

    from kforge.kicad import kicad_cli

    about = subprocess.run(
        [kicad_cli(), "version", "--format", "about"],
        capture_output=True, text=True, check=False,
    ).stdout  # fmt: skip
    return "11.0.0-rc1" in about


@pytest.mark.kicad
@pytest.mark.ipc
def test_labels_on_kicad_11(tmp_path):
    """board labels on KiCad 11 gives the labels KiCad 10 gives, and the
    same bytes twice. KiCad 11.0.0-rc1 drops the angle of a footprint's
    text set through its API (fixed after rc1), so there labels refuses
    and leaves the board as it was."""
    from kforge.board import labels
    from kforge.board.label_plan import labels_on

    boards = []
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        pcb = _example(tmp_path / name)
        before = pcb.read_bytes()
        if _rc1():
            with pytest.raises(ForgeError, match="not where kforge put them"):
                labels(pcb)
            assert pcb.read_bytes() == before
            return
        report = labels(pcb)
        assert (report.placed, report.fab) == (10, ["FID2", "FID3", "R3"])
        boards.append(pcb.read_bytes())
    assert boards[0] == boards[1]
    plan = {p.uuid: p for p in plan_labels(EXAMPLE / "qwiic-power.kicad_pcb").labels}
    found = labels_on(tmp_path / "a" / "qwiic-power.kicad_pcb")
    got = sorted((plan[u].ref, *found[u][:3]) for u in plan)
    assert got == sorted(EXAMPLE_LABELS)
