"""kforge.board.clearance: whether new copper fits, answered as KiCad's DRC
answers it, from the board file with no KiCad; and board widen's decisions
(kforge.board.widen_plan), which are made on it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board.clearance import Circle, Copper, Rules, Seg, collide, collide_circle
from kforge.board.edits import AddTrack, SetTrack
from kforge.board.widen_plan import finding_caps, plan_widen
from tests.typing_helpers import only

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


def test_arcs_collide_as_pcbnew_says():
    """Strokes and vias probed against arc tracks and the rounded corners
    and round hole of a board's edge, at clearances from 0 to 1.2 mm and
    at the one where each first meets: kforge answers as KiCad 10.0.9's
    pcbnew does at every one (tests/fixtures/board/clearance-arcs.json).
    kforge drew an arc track as EDA_SHAPE turns a drawn arc, where KiCad
    takes its three points as they are, and measured an arc's sweep by
    its mid as older KiCad did: both a few nanometres off, and on an arc
    of more than a half turn whole millimetres."""
    data = json.loads((FIXTURES / "clearance-arcs.json").read_text())
    copper = Copper(FIXTURES / "clearance-arcs.kicad_pcb")
    shapes = {i.uuid: i.shapes for i in [*copper.items, *copper.edges]}
    assert data["source"] == "KiCad 10.0.9" and len(data["probes"]) == 180
    wrong = []
    for row in data["probes"]:
        if "via" in row:
            at, width, drill = row["via"]
            v = copper.via_candidate(tuple(at), width, drill, "")
            probe = v.shape("F.Cu")
        else:
            a, b, width = row["stroke"]
            probe = Seg(tuple(a), tuple(b), width)
        for m, want in row["answers"]:
            if isinstance(probe, Seg):
                got = any(collide(probe, s, m) for s in shapes[row["item"]])
            else:
                got = any(collide_circle(probe, s, m) for s in shapes[row["item"]])
            if got != want:
                wrong.append((row, m, want))
    assert wrong == []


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


# --- vias


_HOLE = """
(footprint "TP" (layer "F.Cu") (at 15 15)
  (property "Reference" "TP1" (at 0 0) (layer "F.SilkS") (hide yes))
  (pad "1" thru_hole circle (at 0 0) (size 1.2 1.2) (drill 0.8) (layers "*.Cu")
    (net 2 "GND") (uuid "77777777-7777-4777-8777-777777777777")))
"""


def _via(copper, x_mm, y_mm, net="VBUS", width=600_000, drill=300_000):
    return copper.via_candidate((round(x_mm * MM), round(y_mm * MM)), width, drill, net)


def test_a_via_keeps_the_class_clearance_from_another_net_s_track(tmp_path):
    """GND's 0.2 mm track runs along y = 11 mm: a 0.6 mm VBUS via fits
    where its ring is 0.2 mm (less DRC's epsilon) from the track's edge."""
    copper = Copper(_board(tmp_path, _EDGE + _GND))
    fits = 11 * MM - 100_000 - 200_000 + 500 - 300_000
    assert copper.via_blocker(_via(copper, 15, fits / MM)) is None
    assert copper.via_blocker(_via(copper, 15, (fits + 1) / MM)) == "track of GND"


def test_a_via_s_hole_keeps_the_hole_to_hole_web(tmp_path):
    """Two drilled holes, whatever their nets, keep KiCad's hole-to-hole
    minimum (0.25 mm by default) less DRC's epsilon between them: the
    pad's 0.8 mm hole and a 0.3 mm via hole."""
    copper = Copper(_board(tmp_path, _EDGE + _HOLE))
    # Same net, so only the holes are asked; a small ring keeps the copper
    # clear of the pad's.
    gap = 400_000 + 150_000 + 250_000 - 500

    def at(d):
        return copper.via_blocker(
            copper.via_candidate((15 * MM + d, 15 * MM), 300_000, 300_000, "GND")
        )

    assert at(gap) is None
    assert at(gap - 1) == "hole of TP1:1"


def test_a_via_keeps_its_hole_clear_of_another_net_s_copper(tmp_path):
    """The board's hole clearance (0.25 mm by default) holds between the
    via's hole and GND's track even where its ring would fit."""
    copper = Copper(_board(tmp_path, _EDGE + _GND))
    # A ring no bigger than its hole: the hole is what is asked.
    y = 11 * MM - 100_000 - 250_000 + 500 - 150_000
    v = copper.via_candidate((15 * MM, y), 300_000, 300_000, "VBUS")
    assert copper.via_blocker(v) is None
    v = copper.via_candidate((15 * MM, y + 1), 300_000, 300_000, "VBUS")
    assert copper.via_blocker(v) == "track of GND"


def test_a_via_keeps_the_edge_clearance_and_stays_on_the_board(tmp_path):
    copper = Copper(_board(tmp_path, _EDGE))
    fits = 20 * MM - 500_000 + 500 - 300_000
    assert copper.via_blocker(_via(copper, 15, fits / MM)) is None
    assert copper.via_blocker(_via(copper, 15, (fits + 1) / MM)) == "the board edge"
    assert copper.via_blocker(_via(copper, 15, 25)) == "outside the board"


_NO_VIAS = """
(zone (net 0) (net_name "") (layers "F.Cu" "B.Cu") (uuid "88888888-8888-4888-8888-888888888888")
  (name "no vias") (hatch edge 0.5)
  (keepout (tracks allowed) (vias not_allowed) (pads allowed) (copperpour allowed)
    (footprints allowed))
  (polygon (pts (xy 5 5) (xy 8 5) (xy 8 8) (xy 5 8))))
"""


def test_a_rule_area_that_forbids_vias_keeps_the_ring_out(tmp_path):
    """KiCad flags a via whose ring reaches into a rule area that forbids
    vias; the same area lets a track through."""
    copper = Copper(_board(tmp_path, _EDGE + _NO_VIAS))
    assert copper.via_blocker(_via(copper, 8.29, 6)) == "rule area no vias"
    assert copper.via_blocker(_via(copper, 8.31, 6)) is None
    t = copper.candidate((6 * MM, 2 * MM), (6 * MM, 10 * MM), 200_000, "F.Cu", "VBUS")
    assert copper.blocker(t) is None


def test_a_custom_hole_to_hole_rule_sets_the_web(tmp_path):
    rule = '(rule "web" (constraint hole_to_hole (min 0.5mm)))\n'
    copper = Copper(_board(tmp_path, _EDGE + _HOLE, rule))
    gap = 400_000 + 150_000 + 500_000 - 500

    def at(d):
        return copper.via_blocker(
            copper.via_candidate((15 * MM + d, 15 * MM), 300_000, 300_000, "GND")
        )

    assert at(gap) is None
    assert at(gap - 1) == "hole of TP1:1"


def test_a_back_drilled_via_is_refused(tmp_path):
    via = (
        '(via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1)'
        ' (backdrill (size 0.5) (layers "B.Cu" "F.Cu"))'
        ' (uuid "99999999-9999-4999-8999-999999999999"))\n'
    )
    with pytest.raises(ForgeError, match="back-drilled"):
        Copper(_board(tmp_path, _EDGE + via))


# --- board fixvias' decisions

_IN_PAD = (
    '(via (at 29.5 10) (size 0.4) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1)'
    ' (uuid "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"))\n'
)
_SMALL = (
    '(via (at 5 15) (size 0.4) (drill 0.2) (layers "F.Cu" "B.Cu") (net 2)'
    ' (uuid "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"))\n'
)


def test_fixvias_moves_a_via_out_of_its_pad_and_joins_it_again(tmp_path):
    """A VBUS via at the centre of R1's VBUS pad goes to the nearest spot
    whose ring clears every SMD pad and that KiCad's DRC would pass, at
    the class via size; the track that met it and the pad are joined to
    the new spot from where they were."""
    from kforge.board.edits import SetVia
    from kforge.board.fixvias_plan import plan_fixvias

    edge = _EDGE.replace("(end 30 20)", "(end 40 20)")
    pcb = _board(tmp_path, edge + _INTO_PAD + _PADS + _IN_PAD)
    plan = plan_fixvias(pcb, [])
    (move, *tracks) = plan.edits
    assert isinstance(move, SetVia) and move.uuid.startswith("aaaaaaaa")
    assert (move.width, move.drill) == (600_000, 300_000)
    assert plan.changed == 1 and plan.unplaced == []
    old = (29_500_000, 10 * MM)
    assert [(t.start, t.end, t.width, t.layer) for t in only(tracks, AddTrack)] == [
        (old, move.at, 250_000, "F.Cu")
    ]
    copper = Copper(pcb)
    v = copper.via_candidate(move.at, 600_000, 300_000, "VBUS")
    (me,) = [i for i in copper.items if i.kind == "via"]
    assert copper.via_blocker(v, skip=(me,)) is None
    pads = [i for i in copper.items if i.kind == "pad"]
    reach = 300_000
    assert not any(
        collide_circle(Circle(move.at, reach), s, 0) for p in pads for s in p.shapes
    )


def test_fixvias_resizes_a_via_drc_is_content_with_and_leaves_it_there(tmp_path):
    from kforge.board.edits import SetVia
    from kforge.board.fixvias_plan import plan_fixvias

    pcb = _board(tmp_path, _EDGE + _SMALL)
    plan = plan_fixvias(pcb, [])
    assert plan.edits == [
        SetVia(
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", (5 * MM, 15 * MM), 600_000, 300_000
        )
    ]
    assert plan.changed == 1


def test_fixvias_takes_out_a_stuck_plane_via_once(tmp_path):
    """A GND via DRC flags, with nowhere to go, is removed when GND is a
    plane net, and counted once: the old step counted a via it both grew
    and removed twice."""
    from kforge.board.edits import Remove
    from kforge.board.fixvias_plan import plan_fixvias

    pcb = _board(tmp_path, _EDGE + _SMALL)
    plan = plan_fixvias(pcb, [(5 * MM, 15 * MM)], search_nm=0, plane_nets=("GND",))
    assert plan.edits == [Remove(("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",))]
    assert plan.changed == 1 and plan.unplaced == []
    plan = plan_fixvias(pcb, [(5 * MM, 15 * MM)], search_nm=0)
    assert plan.unplaced == ["GND via at 5.00,15.00"]


def _classes(pcb: Path, classes: list[dict], assignments: dict[str, str]) -> None:
    """Give the board's project these net classes and assignments."""
    pro = pcb.with_suffix(".kicad_pro")
    settings = json.loads(pro.read_text())
    settings["net_settings"]["classes"] = classes
    settings["net_settings"]["netclass_assignments"] = assignments
    pro.write_text(json.dumps(settings))


_VBUS_SMALL = (
    '(via (at 5 15) (size 0.4) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1)'
    ' (uuid "cccccccc-cccc-4ccc-8ccc-cccccccccccc"))\n'
)


def test_fixvias_grows_each_via_to_its_own_net_class_s_via(tmp_path):
    """VBUS is in class Power, whose via is 0.8/0.4 mm; GND is in Default,
    0.6/0.3 mm. Each via grows to its own class's via."""
    from kforge.board.edits import SetVia
    from kforge.board.fixvias_plan import plan_fixvias

    pcb = _board(
        tmp_path, _EDGE + _SMALL + _VBUS_SMALL.replace("(at 5 15)", "(at 25 15)")
    )
    _classes(
        pcb,
        [
            {
                "name": "Default",
                "clearance": 0.2,
                "via_diameter": 0.6,
                "via_drill": 0.3,
            },
            {"name": "Power", "clearance": 0.2, "via_diameter": 0.8, "via_drill": 0.4},
        ],
        {"VBUS": "Power"},
    )
    plan = plan_fixvias(pcb, [])
    assert sorted(only(plan.edits, SetVia), key=lambda e: e.uuid) == [
        SetVia(
            "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", (5 * MM, 15 * MM), 600_000, 300_000
        ),
        SetVia(
            "cccccccc-cccc-4ccc-8ccc-cccccccccccc", (25 * MM, 15 * MM), 800_000, 400_000
        ),
    ]


# A small VBUS via 0.55 mm above GND's track (centre to centre): its 0.4 mm
# ring keeps the 0.2 mm clearance, a 0.6 mm one would not.
_CROWDED = (
    '(via (at 15 10.45) (size 0.4) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1)'
    ' (uuid "dddddddd-dddd-4ddd-8ddd-dddddddddddd"))\n'
)


def test_fixvias_moves_a_via_that_would_collide_where_it_grows(tmp_path):
    from kforge.board.edits import SetVia
    from kforge.board.fixvias_plan import plan_fixvias

    pcb = _board(tmp_path, _EDGE + _GND + _CROWDED)
    plan = plan_fixvias(pcb, [])
    (move,) = plan.edits
    assert isinstance(move, SetVia) and (move.width, move.drill) == (600_000, 300_000)
    assert move.at != (15 * MM, 10_450_000)
    copper = Copper(pcb)
    (me,) = [i for i in copper.items if i.kind == "via"]
    v = copper.via_candidate(move.at, 600_000, 300_000, "VBUS")
    assert copper.via_blocker(v, skip=(me,)) is None
    assert plan.changed == 1 and plan.unplaced == []


def test_fixvias_leaves_a_via_that_cannot_grow_anywhere_and_says_so(tmp_path):
    from kforge.board.fixvias_plan import plan_fixvias

    pcb = _board(tmp_path, _EDGE + _GND + _CROWDED)
    plan = plan_fixvias(pcb, [], search_nm=0)
    assert plan.edits == [] and plan.changed == 0
    assert plan.unplaced == ["VBUS via at 15.00,10.45"]


# --- board stitch's decisions

_R2 = """
(footprint "R_0402" (layer "F.Cu") (at 15 10)
  (property "Reference" "R2" (at 0 0) (layer "F.SilkS") (hide yes))
  (pad "1" smd roundrect (at -0.5 0) (size 0.6 0.5) (layers "F.Cu") (roundrect_rratio 0.25)
    (net 1 "VBUS") (uuid "77777777-7777-4777-8777-777777777777"))
  (pad "2" smd roundrect (at 0.5 0) (size 0.6 0.5) (layers "F.Cu") (roundrect_rratio 0.25)
    (net 2 "GND") (uuid "88888888-8888-4888-8888-888888888888")))
"""
_STRANDED = {"kind": "pad", "ref": "R2", "pad": "2", "net": "GND"}


def test_stitch_drops_a_via_beside_a_stranded_pad_where_drc_would_pass_it(tmp_path):
    """R2's GND pad, stranded: a via as near as it fits, its ring clear of
    every SMD pad, joined to the pad's centre by a track."""
    from kforge.board.edits import AddVia
    from kforge.board.fixvias_plan import MASK_NM
    from kforge.board.stitch_plan import plan_stitch

    pcb = _board(tmp_path, _EDGE + _R2)
    plan = plan_stitch(pcb, [_STRANDED], (600_000, 300_000), 250_000, 3 * MM, MM)
    track, via = plan.edits
    assert isinstance(via, AddVia) and (via.width, via.drill, via.net) == (
        600_000, 300_000, "GND",
    )  # fmt: skip
    assert track == AddTrack((15_500_000, 10 * MM), via.at, 250_000, "F.Cu", "GND")
    assert isinstance(track, AddTrack)
    copper = Copper(pcb)
    v = copper.via_candidate(via.at, 600_000, 300_000, "GND")
    assert copper.via_blocker(v) is None
    t = copper.candidate(track.start, track.end, 250_000, "F.Cu", "GND")
    assert copper.blocker(t) is None
    pads = [i for i in copper.items if i.kind == "pad"]
    assert not any(
        collide_circle(Circle(via.at, 300_000), s, 0) for p in pads for s in p.shapes
    )
    assert not any(
        collide_circle(Circle(via.at, 150_000 + MASK_NM), s, 0)
        for p in pads
        for s in p.shapes
    )
    assert plan.added == [
        {
            "label": "R2:2",
            "net": "GND",
            "via": list(via.at),
            "radius": 300_000,
            "track": [*track.start, *track.end],
            "layer": "F.Cu",
            "half": 125_000,
        }
    ]
    assert plan.unplaced == []


def test_stitch_joins_a_stranded_pad_to_a_via_of_its_net_close_by(tmp_path):
    """A GND via 2 mm off: a straight track to it, and no new via."""
    from kforge.board.stitch_plan import plan_stitch

    via = (
        '(via (at 17.5 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2)'
        ' (uuid "99999999-9999-4999-8999-999999999999"))\n'
    )
    pcb = _board(tmp_path, _EDGE + _R2 + via)
    plan = plan_stitch(pcb, [_STRANDED], (600_000, 300_000), 250_000, 3 * MM, MM)
    assert plan.edits == [
        AddTrack((15_500_000, 10 * MM), (17_500_000, 10 * MM), 250_000, "F.Cu", "GND")
    ]


def test_stitch_names_a_stranded_pad_with_no_spot_in_reach(tmp_path):
    from kforge.board.stitch_plan import plan_stitch

    pcb = _board(tmp_path, _EDGE + _R2)
    plan = plan_stitch(pcb, [_STRANDED], (600_000, 300_000), 250_000, 0, MM)
    assert plan.edits == [] and plan.unplaced == ["R2:2"]


def test_stitch_gives_a_pour_island_with_no_via_one(tmp_path):
    """A GND pour on F.Cu filled as one island with no via in it: one via,
    where its ring lies inside the island."""
    from kforge.board.edits import AddVia
    from kforge.board.stitch_plan import plan_islands

    zone = (
        '(zone (net 2) (net_name "GND") (layer "F.Cu")'
        ' (uuid "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")'
        " (polygon (pts (xy 2 2) (xy 8 2) (xy 8 8) (xy 2 8)))"
        ' (filled_polygon (layer "F.Cu") (pts (xy 2 2) (xy 8 2) (xy 8 8) (xy 2 8))))\n'
    )
    pcb = _board(tmp_path, _EDGE + zone)
    plan = plan_islands(pcb, ["GND"], (600_000, 300_000))
    # The grid starts a ring's radius in from the top left; the first row's
    # rings touch the top edge, which PointInside counts outside, so the
    # via sits one step down.
    assert plan.edits == [AddVia((2_300_000, 2_550_000), 600_000, 300_000, "GND")]
    assert plan.added == [
        {
            "label": "GND island",
            "net": "GND",
            "via": [2_300_000, 2_550_000],
            "radius": 300_000,
            "track": None,
        }
    ]


_VIA_OFF_SMD = (
    '(rule "via clear of SMD pads"\n'
    "  (constraint physical_clearance (min 0.05mm))\n"
    "  (condition \"A.Type == 'Via' && B.Type == 'Pad' && B.Pad_Type == 'SMD'\"))\n"
)


def test_a_physical_clearance_is_held_to_the_nanometre(tmp_path):
    """KiCad's physical clearance test takes no epsilon off the rule
    (drc_test_provider_physical_clearance.cpp, testItemAgainstItem), where
    the copper clearance test does. kforge took it off both, so stitch put
    a via 76 nm inside dyad.ink main's 0.05 mm via-to-SMD-pad rule, and
    KiCad's DRC flagged it. A GND via above R2's own GND pad, whose top
    edge is at y = 9.75 mm."""
    pcb = _board(tmp_path, _EDGE + _R2, dru=_VIA_OFF_SMD)
    copper = Copper(pcb)

    def blocker(gap_nm: int):
        y = 9_750_000 - 300_000 - gap_nm
        return copper.via_blocker(
            copper.via_candidate((15_500_000, y), 600_000, 300_000, "GND")
        )

    assert blocker(50_000 - 200) == "R2:2"
    assert blocker(50_000 + 200) is None


def test_a_net_takes_its_class_track_width_as_kicad_s_effective_class_does(
    tmp_path,
):
    """Each field from the first class by priority that sets it, then
    Default's, then NETCLASS's own 0.2 mm (netclass.cpp)."""
    pcb = _project(
        tmp_path,
        [
            {"name": "Default", "track_width": 0.25, "priority": 2147483647},
            {"name": "Sense", "priority": 1},
            {"name": "Power", "track_width": 0.5, "priority": 2},
        ],
        {"/SENSE": ["Sense"], "/VIN": ["Sense", "Power"]},
    )
    rules = Rules(pcb)
    assert rules.track_width("/SENSE") == 250_000
    assert rules.track_width("/VIN") == 500_000
    assert rules.track_width("/OTHER") == 250_000
    _project(tmp_path, [{"name": "Default"}])
    assert Rules(pcb).track_width("/OTHER") == 200_000


_POWER = [
    {"name": "Default", "clearance": 0.2, "track_width": 0.2,
     "via_diameter": 0.6, "via_drill": 0.3},
    {"name": "Power", "clearance": 0.2, "track_width": 0.3,
     "via_diameter": 0.8, "via_drill": 0.4, "priority": 1},
]  # fmt: skip


def test_stitch_gives_each_net_its_own_class_via_and_track(tmp_path):
    """R2's VBUS pad is in class Power (0.8/0.4 mm via, 0.3 mm track), its
    GND pad in Default (0.6/0.3, 0.2): both stranded, each is stitched with
    its own class's via and track, as the router and DRC take them."""
    from kforge.board.edits import AddVia
    from kforge.board.stitch_plan import plan_stitch

    pcb = _board(tmp_path, _EDGE + _R2)
    _classes(pcb, _POWER, {"VBUS": "Power"})
    vbus = {"kind": "pad", "ref": "R2", "pad": "1", "net": "VBUS"}
    plan = plan_stitch(pcb, [vbus, _STRANDED], None, None, 3 * MM, MM)
    assert all(isinstance(e, (AddVia, AddTrack)) for e in plan.edits)
    sizes = {
        (type(e).__name__, e.net): (e.width, e.drill) if isinstance(e, AddVia)
        else e.width
        for e in plan.edits
        if isinstance(e, (AddVia, AddTrack))
    }  # fmt: skip
    assert sizes == {
        ("AddTrack", "VBUS"): 300_000,
        ("AddVia", "VBUS"): (800_000, 400_000),
        ("AddTrack", "GND"): 200_000,
        ("AddVia", "GND"): (600_000, 300_000),
    }
    assert plan.unplaced == []


def test_stitch_takes_a_given_track_width_for_every_net(tmp_path):
    from kforge.board.stitch_plan import plan_stitch

    pcb = _board(tmp_path, _EDGE + _R2)
    _classes(pcb, _POWER, {"VBUS": "Power"})
    vbus = {"kind": "pad", "ref": "R2", "pad": "1", "net": "VBUS"}
    plan = plan_stitch(pcb, [vbus, _STRANDED], None, 250_000, 3 * MM, MM)
    assert {e.width for e in plan.edits if isinstance(e, AddTrack)} == {250_000}


def test_stitch_gives_a_pour_island_its_net_class_s_via(tmp_path):
    from kforge.board.edits import AddVia
    from kforge.board.stitch_plan import plan_islands

    zone = (
        '(zone (net 1) (net_name "VBUS") (layer "F.Cu")'
        ' (uuid "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")'
        " (polygon (pts (xy 2 2) (xy 8 2) (xy 8 8) (xy 2 8)))"
        ' (filled_polygon (layer "F.Cu") (pts (xy 2 2) (xy 8 2) (xy 8 8) (xy 2 8))))\n'
    )
    pcb = _board(tmp_path, _EDGE + zone)
    _classes(pcb, _POWER, {"VBUS": "Power"})
    (via,) = plan_islands(pcb, ["VBUS"]).edits
    assert isinstance(via, AddVia) and (via.width, via.drill) == (800_000, 400_000)


def test_stitch_refuses_a_class_track_width_of_nothing(tmp_path):
    """IDEN45's timer board has a Default class with a 0 mm track (and a
    5 mm via): stitch drew 0 mm tracks from it. A class size of nothing is
    refused, naming the net, unless a width is given."""
    from kforge.board.stitch_plan import plan_stitch

    pcb = _board(tmp_path, _EDGE + _R2)
    _classes(pcb, [{"name": "Default", "clearance": 0.2, "track_width": 0.0}], {})
    with pytest.raises(ForgeError, match="GND.*track width of 0.*--track"):
        plan_stitch(pcb, [_STRANDED], None, None, 3 * MM, MM)
    plan = plan_stitch(pcb, [_STRANDED], None, 250_000, 3 * MM, MM)
    assert plan.unplaced == []


def test_stitch_refuses_a_class_via_of_nothing(tmp_path):
    from kforge.board.stitch_plan import plan_islands, plan_stitch

    pcb = _board(tmp_path, _EDGE + _R2)
    _classes(pcb, [{"name": "Default", "via_diameter": 0.0, "via_drill": 0.0}], {})
    with pytest.raises(ForgeError, match="GND.*via of 0"):
        plan_stitch(pcb, [_STRANDED], None, 250_000, 3 * MM, MM)
    plan = plan_stitch(pcb, [_STRANDED], (600_000, 300_000), 250_000, 3 * MM, MM)
    assert plan.unplaced == []
    assert plan_islands(pcb, ["GND"]).edits == []  # no pour, no via asked


# U1: a 3 x 3 mm GND exposed pad (marked heatsink) and a signal pin beside it.
def _qfn(ep_size: float = 3.0, ref: str = "U1") -> str:
    return f"""(footprint "QFN" (layer "F.Cu") (at 15 10)
  (uuid "aaaaaaaa-0000-4000-8000-000000000001")
  (property "Reference" "{ref}" (at 0 -3 0) (layer "F.SilkS")
    (uuid "aaaaaaaa-0000-4000-8000-000000000002"))
  (pad "1" smd rect (at -3 0) (size 0.4 0.8) (layers "F.Cu") (net 1 "VBUS")
    (uuid "aaaaaaaa-0000-4000-8000-000000000003"))
  (pad "41" smd rect (at 0 0) (size {ep_size} {ep_size}) (layers "F.Cu")
    (property pad_prop_heatsink) (net 2 "GND")
    (uuid "aaaaaaaa-0000-4000-8000-000000000004")))
"""


_GND_POUR = (
    '(zone (net 2) (net_name "GND") (layer "B.Cu")'
    ' (uuid "bbbbbbbb-0000-4000-8000-000000000001")'
    " (polygon (pts (xy 1 1) (xy 29 1) (xy 29 19) (xy 1 19))))\n"
)
# A board declared plugged and capped, as a via-in-pad build is.
_PLUGGED = "(setup (plugging (front yes) (back yes)) (capping yes))\n"
_EXPOSED = {
    "kind": "exposed_pad", "ref": "U1", "pad": "41", "x": 15.0, "y": 10.0,
    "min_side": 3.0,
}  # fmt: skip


def test_stitch_puts_a_via_at_the_centre_of_an_exposed_pad(tmp_path):
    """The planner puts a via of the pad's net at its centre, with no track,
    on a board declared plugged and capped."""
    from kforge.board.edits import AddVia
    from kforge.board.stitch_plan import EXPOSED, plan_stitch

    pcb = _board(tmp_path, _PLUGGED + _EDGE + _qfn() + _GND_POUR)
    plan = plan_stitch(pcb, [_EXPOSED], (600_000, 300_000), 250_000, 3 * MM, MM)
    assert plan.edits == [AddVia((15 * MM, 10 * MM), 600_000, 300_000, "GND")]
    assert [g["label"] for g in plan.added] == ["U1:41" + EXPOSED]
    assert plan.unplaced == []


def test_stitch_leaves_an_exposed_pad_that_already_has_a_via(tmp_path):
    from kforge.board.stitch_plan import plan_stitch

    via = (
        '(via (at 15 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2)'
        ' (uuid "99999999-9999-4999-8999-999999999999"))\n'
    )
    pcb = _board(tmp_path, _PLUGGED + _EDGE + _qfn() + _GND_POUR + via)
    plan = plan_stitch(pcb, [_EXPOSED], (600_000, 300_000), 250_000, 3 * MM, MM)
    assert plan.edits == [] and plan.unplaced == []


def test_stitch_refuses_an_exposed_pad_on_a_board_not_declared_plugged_and_capped(
    tmp_path,
):
    from kforge.board.stitch_plan import NOT_DECLARED, plan_stitch

    pcb = _board(tmp_path, _EDGE + _qfn() + _GND_POUR)
    plan = plan_stitch(pcb, [_EXPOSED], (600_000, 300_000), 250_000, 3 * MM, MM)
    assert plan.edits == []
    assert plan.unplaced == ["U1:41" + NOT_DECLARED]
    assert "declare them in the board setup" in NOT_DECLARED


def test_stitch_reports_an_exposed_pad_narrower_than_the_via(tmp_path):
    from kforge.board.stitch_plan import plan_stitch

    pcb = _board(tmp_path, _PLUGGED + _EDGE + _qfn(ep_size=0.5) + _GND_POUR)
    target = {**_EXPOSED, "min_side": 0.5}
    plan = plan_stitch(pcb, [target], (600_000, 300_000), 250_000, 3 * MM, MM)
    assert plan.edits == []
    assert plan.unplaced == ["U1:41 (pad narrower than the via)"]


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_stitch_gives_every_exposed_pad_pcb_place_flags_a_via(tmp_path):
    """After a route, PCB-PLACE failed an exposed ground pad with no via and
    stitch found nothing to do. Now stitch names the pad, fills it, and the
    gate's own rule finds none left."""
    from kforge.board import stitch
    from kforge.gates.pcb_place import exposed_pads_without_a_via
    from kforge.model.from_pcb import load_pcb

    pcb = _board(tmp_path, _PLUGGED + _EDGE + _qfn() + _GND_POUR)
    _, bare = exposed_pads_without_a_via(load_pcb(pcb))
    assert [(p.ref, l.number) for p, l in bare] == [("U1", "41")]
    report = stitch(pcb, ["GND"])
    assert report.in_exposed_pads == ["U1:41"]
    assert report.unplaced == []
    _, bare = exposed_pads_without_a_via(load_pcb(pcb))
    assert bare == []
    # A second run adds nothing.
    again = stitch(pcb, ["GND"])
    assert again.in_exposed_pads == []
