"""kforge.board.clearance: whether new copper fits, answered as KiCad's DRC
answers it, from the board file with no KiCad; and board widen's decisions
(kforge.board.widen_plan), which are made on it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board.clearance import Copper, Rules, Seg, collide
from kforge.board.edits import AddTrack, SetTrack
from kforge.board.widen_plan import finding_caps, plan_widen

FIXTURES = Path(__file__).parent / "fixtures" / "board"
MM = 1_000_000


def _threshold(seg: Seg, shapes) -> int | None:
    """The least clearance at which the stroke meets any of shapes."""

    def hit(m: int) -> bool:
        return any(collide(seg, s, m) for s in shapes)

    if hit(0):
        return 0
    lo, hi = 0, 5 * MM
    if not hit(hi):
        return None
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if hit(mid):
            hi = mid
        else:
            lo = mid
    return hi


def test_collide_answers_as_pcbnew_for_every_kind_of_copper():
    """Probe strokes against pads of every shape at odd angles, on a turned
    and a flipped footprint, tracks, arc tracks, vias and drawn copper: the
    least clearance at which each meets is the one pcbnew's SHAPE::Collide
    gives, to the nanometre (tests/fixtures/board/clearance-collide.json,
    from KiCad 10.0.9's pcbnew)."""
    want = json.loads((FIXTURES / "clearance-collide.json").read_text())["probes"]
    copper = Copper(FIXTURES / "copper.kicad_pcb")
    items = {i.uuid: i for i in copper.items}
    assert len(want) == 96
    for row in want:
        seg = Seg(tuple(row["a"]), tuple(row["b"]), row["width"])
        got = _threshold(seg, items[row["item"]].shapes)
        assert got == row["collides_from"], row


def _project(tmp_path: Path, classes: list[dict], assign: dict | None = None):
    rules = {"min_clearance": 0.1, "min_hole_clearance": 0.25}
    pro = {
        "board": {"design_settings": {"rules": rules}},
        "net_settings": {"classes": classes, "netclass_assignments": assign},
    }
    (tmp_path / "b.kicad_pro").write_text(json.dumps(pro))
    return tmp_path / "b.kicad_pcb"


def test_a_net_class_that_sets_no_clearance_takes_the_next_one_s(tmp_path):
    """KiCad 10 lets a net class leave its clearance unset; the net then
    takes the clearance of its next class by priority that sets one, and
    Default's at last (NET_SETTINGS::GetEffectiveNetClass). IDEN45's
    boards have classes like that."""
    pcb = _project(
        tmp_path,
        [
            {"name": "Default", "clearance": 0.2, "priority": 2147483647},
            {"name": "5V", "clearance": None, "priority": 1},
            {"name": "HV", "clearance": 0.5, "priority": 2},
        ],
        {"/5V": ["5V"], "/MAINS": ["5V", "HV"]},
    )
    rules = Rules(pcb)
    assert rules.netclass("/5V") == ("5V", 200_000)
    assert rules.netclass("/MAINS") == ("5V", 500_000)
    assert rules.netclass("/OTHER") == ("Default", 200_000)


def _board(tmp_path: Path, body: str, dru: str = "") -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
        '  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
        '  (net 0 "") (net 1 "VBUS") (net 2 "GND")\n' + body + ")\n"
    )
    pro = {
        "board": {"design_settings": {"rules": {"min_clearance": 0.1}}},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]},
    }
    (tmp_path / "b.kicad_pro").write_text(json.dumps(pro))
    if dru:
        (tmp_path / "b.kicad_dru").write_text("(version 1)\n" + dru)
    return pcb


_TRACK = (
    '(segment (start 10 10) (end 20 10) (width 0.25) (layer "F.Cu") (net 1)'
    ' (uuid "11111111-1111-4111-8111-111111111111"))\n'
)
# GND's track 1 mm below VBUS's: room for VBUS at 1.2 mm with 0.2 mm left,
# less half GND's 0.2 mm width.
_GND = (
    '(segment (start 10 11) (end 20 11) (width 0.2) (layer "F.Cu") (net 2)'
    ' (uuid "22222222-2222-4222-8222-222222222222"))\n'
)


def test_a_track_may_come_as_near_as_drc_s_epsilon_allows(tmp_path):
    """KiCad's DRC passes copper half a micron inside the clearance
    (DRC_TEST_PROVIDER_CLEARANCE_BASE's epsilon) and flags it a nanometre
    nearer. The old widen stopped a step short of the clearance itself."""
    copper = Copper(_board(tmp_path, _TRACK + _GND))
    (vbus,) = [i for i in copper.items if i.net == "VBUS"]
    # The gap is 1 mm less half of each width; 0.2 mm is the class clearance.
    fits = 2 * (MM - 100_000 - 200_000 + 500)

    def blocker(width):
        t = copper.candidate(
            (10 * MM, 10 * MM), (20 * MM, 10 * MM), width, "F.Cu", "VBUS"
        )
        return copper.blocker(t, skip=(vbus,))

    assert blocker(fits) is None
    assert blocker(fits + 2) == "track of GND"
    # --clearance is a floor on top of KiCad's rules.
    t = copper.candidate((10 * MM, 10 * MM), (20 * MM, 10 * MM), fits, "F.Cu", "VBUS")
    assert copper.blocker(t, floor=300_000, skip=(vbus,)) == "track of GND"


def test_which_track_drc_asks_first_follows_their_ids(tmp_path):
    """Two strokes round their half widths each its own way, and DRC asks
    the one with the lower id first: a track an odd width wide fits a
    nanometre nearer when the other track's id is lower. Unknown (a track
    not yet made) takes the stricter answer."""
    copper = Copper(_board(tmp_path, _TRACK + _GND))
    (vbus,) = [i for i in copper.items if i.net == "VBUS"]
    a, b = (10 * MM, 10 * MM), (20 * MM, 10 * MM)
    odd = 2 * (MM - 100_000 - 200_000 + 500) + 1

    def blocker(uuid):
        t = copper.candidate(a, b, odd, "F.Cu", "VBUS", uuid)
        return copper.blocker(t, skip=(vbus,))

    assert blocker("11111111-1111-4111-8111-111111111111") == "track of GND"
    assert blocker("99999999-9999-4999-8999-999999999999") is None
    assert blocker(None) == "track of GND"


def test_a_custom_rule_sets_the_clearance_of_the_pair_it_matches(tmp_path):
    rule = (
        '(rule "wide" (constraint clearance (min 0.4mm))'
        " (condition \"A.NetName == 'GND'\"))\n"
    )
    copper = Copper(_board(tmp_path, _TRACK + _GND, rule))
    (vbus,) = [i for i in copper.items if i.net == "VBUS"]
    a, b = (10 * MM, 10 * MM), (20 * MM, 10 * MM)
    # 1 mm apart, less half GND's width and 0.4 mm (less the epsilon).
    fits = 2 * (MM - 100_000 - 400_000 + 500)
    t = copper.candidate(a, b, fits, "F.Cu", "VBUS")
    assert copper.blocker(t, skip=(vbus,)) is None
    t = copper.candidate(a, b, fits + 2, "F.Cu", "VBUS")
    assert copper.blocker(t, skip=(vbus,)) == "track of GND"


def test_a_rule_kforge_cannot_read_refuses(tmp_path):
    rule = (
        '(rule "odd" (constraint clearance (min 0.4mm)) (condition "A.isPlated()"))\n'
    )
    with pytest.raises(ForgeError, match="odd"):
        Copper(_board(tmp_path, _TRACK + _GND, rule))


_EDGE = (
    "(gr_rect (start 0 0) (end 30 20) (stroke (width 0.05) (type default))"
    ' (fill no) (layer "Edge.Cuts") (uuid "33333333-3333-4333-8333-333333333333"))\n'
)


def test_the_board_edge_keeps_the_board_s_edge_clearance(tmp_path):
    """0.5 mm, KiCad's default, from a rectangle's sides at no width."""
    copper = Copper(_board(tmp_path, _EDGE))
    near = 19 * MM

    def blocker(width):
        return copper.blocker(
            copper.candidate((10 * MM, near), (20 * MM, near), width, "F.Cu", "VBUS")
        )

    fits = 2 * (MM - 500_000 + 500)
    assert blocker(fits) is None
    assert blocker(fits + 2) == "the board edge"


# --- board widen's decisions


_PADS = """
(footprint "R_0402" (layer "F.Cu") (at 30 10)
  (property "Reference" "R1" (at 0 0) (layer "F.SilkS") (hide yes))
  (pad "1" smd roundrect (at -0.5 0) (size 0.6 0.5) (layers "F.Cu") (roundrect_rratio 0.25)
    (net 1 "VBUS") (uuid "44444444-4444-4444-8444-444444444444"))
  (pad "2" smd roundrect (at 0.5 0) (size 0.6 0.5) (layers "F.Cu") (roundrect_rratio 0.25)
    (net 2 "GND") (uuid "55555555-5555-4555-8555-555555555555")))
"""
_INTO_PAD = (
    '(segment (start 20 10) (end 29.5 10) (width 0.25) (layer "F.Cu") (net 1)'
    ' (uuid "66666666-6666-4666-8666-666666666666"))\n'
)


def test_widen_widens_to_the_target_where_nothing_is_near(tmp_path):
    pcb = _board(tmp_path, _TRACK)
    edits, changed = plan_widen(pcb, ["VBUS"], 800_000, 50_000)
    assert edits == [
        SetTrack(
            "11111111-1111-4111-8111-111111111111",
            (10 * MM, 10 * MM),
            (20 * MM, 10 * MM),
            800_000,
        )
    ]
    assert [(g["width"], g["orig"]) for g in changed] == [(800_000, 250_000)]


def test_widen_steps_down_to_what_drc_passes(tmp_path):
    """From 2 mm in 0.05 mm steps: at 1.4 mm the track is exactly the class
    clearance from GND's, which DRC passes; 1.45 mm it flags."""
    pcb = _board(tmp_path, _TRACK + _GND)
    _, changed = plan_widen(pcb, ["VBUS"], 2 * MM, 50_000)
    assert [g["width"] for g in changed] == [1_400_000]


def test_widen_necks_the_stretch_into_a_narrower_pad(tmp_path):
    """The last stretch into R1's pad (0.5 mm on its narrow side) is split
    off and kept no wider than the pad; the rest takes the target."""
    pcb = _board(tmp_path, _INTO_PAD + _PADS)
    edits, changed = plan_widen(pcb, ["VBUS"], 800_000, 50_000)
    # The pad's half-length and 0.25 mm: 0.55 mm back from its end.
    cut = (29_500_000 - 550_000, 10 * MM)
    assert edits == [
        AddTrack((29_500_000, 10 * MM), cut, 500_000, "F.Cu", "VBUS"),
        SetTrack(
            "66666666-6666-4666-8666-666666666666", (20 * MM, 10 * MM), cut, 800_000
        ),
    ]
    assert sorted(g["width"] for g in changed) == [500_000, 800_000]


def test_widen_with_caps_touches_only_the_capped_tracks(tmp_path):
    pcb = _board(tmp_path, _TRACK + _INTO_PAD + _PADS)
    key = f"{10 * MM},{10 * MM},{20 * MM},{10 * MM},F.Cu"
    edits, changed = plan_widen(
        pcb, ["VBUS"], 800_000, 50_000, caps={key: {"max": 600_000, "orig": 250_000}}
    )
    assert [g["width"] for g in changed] == [600_000]
    assert [type(e) for e in edits] == [SetTrack]


def test_two_items_alike_are_still_two(tmp_path):
    """Two stubs widen adds can be alike in every field; changing one must
    leave the other on the board (MRBP's V3V3 failed with a KeyError)."""
    copper = Copper(_board(tmp_path, _TRACK))
    a, b = (1 * MM, 1 * MM), (2 * MM, 1 * MM)
    first = copper.track_item(copper.candidate(a, b, 250_000, "F.Cu", "VBUS"))
    second = copper.track_item(copper.candidate(a, b, 250_000, "F.Cu", "VBUS"))
    copper.replace(None, first)
    copper.replace(None, second)
    wider = copper.track_item(copper.candidate(a, b, 500_000, "F.Cu", "VBUS"))
    copper.replace(second, wider)
    near = copper.near(first.box, "F.Cu")
    assert any(i is first for i in near) and any(i is wider for i in near)
    assert not any(i is second for i in near)


def test_copper_never_overlaps_another_net_s_even_at_no_clearance(tmp_path):
    """A board whose classes and minimum all say 0 (IDEN45's timer had a
    Default class at 0 mm) gets no clearance test from KiCad's DRC at all,
    not even for a short. kforge still refuses copper that touches another
    net's: widen put a 3.3 V track over a 5 V one there."""
    pcb = _board(tmp_path, _TRACK + _GND)
    pro = {
        "board": {"design_settings": {"rules": {"min_clearance": 0.0}}},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.0}]},
    }
    (tmp_path / "b.kicad_pro").write_text(json.dumps(pro))
    copper = Copper(pcb)
    (vbus,) = [i for i in copper.items if i.net == "VBUS"]
    a, b = (10 * MM, 10 * MM), (20 * MM, 10 * MM)
    touching = 2 * (MM - 100_000)
    t = copper.candidate(a, b, touching - 2, "F.Cu", "VBUS")
    assert copper.blocker(t, skip=(vbus,)) is None
    t = copper.candidate(a, b, touching, "F.Cu", "VBUS")
    assert copper.blocker(t, skip=(vbus,)) == "track of GND"


def test_finding_caps_depend_on_the_finding_not_on_the_item_named():
    """DRC names different items of one finding from run to run: a pad and
    one of two track ends beside it. The tracks stepped back are the same."""
    widened = [
        {"key": "a", "track": [0, 0, 5 * MM, 0], "width": 500_000, "orig": 250_000},
        {
            "key": "b",
            "track": [0, MM // 2, 0, 3 * MM],
            "width": 500_000,
            "orig": 250_000,
        },
        {
            "key": "far",
            "track": [0, 20 * MM, 5 * MM, 20 * MM],
            "width": 500_000,
            "orig": 250_000,
        },
    ]
    pad, end_a, end_b = (0.0, 0.0), (1.0, 0.0), (0.0, 1.0)
    named_a = finding_caps(widened, [[pad, end_a]], 50_000, MM)
    named_b = finding_caps(widened, [[end_b, pad]], 50_000, MM)
    assert named_a == named_b
    assert set(named_a) == {"a", "b"}
    assert named_a["a"] == {"max": 450_000, "orig": 250_000}
