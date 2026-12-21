"""board fanout's decisions (kforge.board.fanout_plan), made on kforge's own
reading of the board with no KiCad."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board.clearance import Copper
from kforge.board.edits import AddTrack, AddVia
from kforge.board.fanout_plan import plan_fanout
from tests.typing_helpers import only

MM = 1_000_000

_EDGE = (
    "(gr_rect (start 0 0) (end 30 20) (stroke (width 0.05) (type default))"
    ' (fill no) (layer "Edge.Cuts") (uuid "33333333-3333-4333-8333-333333333333"))\n'
)
_R2 = """
(footprint "R_0402" (layer "F.Cu") (at 15 10)
  (property "Reference" "R2" (at 0 0) (layer "F.SilkS") (hide yes))
  (pad "1" smd roundrect (at -0.5 0) (size 0.6 0.5) (layers "F.Cu") (roundrect_rratio 0.25)
    (net 1 "VBUS") (uuid "77777777-7777-4777-8777-777777777777"))
  (pad "2" smd roundrect (at 0.5 0) (size 0.6 0.5) (layers "F.Cu") (roundrect_rratio 0.25)
    (net 2 "GND") (uuid "88888888-8888-4888-8888-888888888888")))
"""
_CLASSES = [
    {"name": "Default", "clearance": 0.2, "track_width": 0.2,
     "via_diameter": 0.6, "via_drill": 0.3},
    {"name": "Power", "clearance": 0.2, "track_width": 0.3,
     "via_diameter": 0.8, "via_drill": 0.4, "priority": 1},
]  # fmt: skip


def _board(tmp_path: Path, body: str, classes=None, assign=None, rules=None) -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
        '  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
        '  (net 0 "") (net 1 "VBUS") (net 2 "GND")\n' + body + ")\n"
    )
    pro = {
        "board": {
            "design_settings": {
                "rules": rules or {"min_clearance": 0.1, "min_track_width": 0.1}
            }
        },
        "net_settings": {
            "classes": _CLASSES if classes is None else classes,
            "netclass_assignments": assign or {},
        },
    }
    (tmp_path / "b.kicad_pro").write_text(json.dumps(pro))
    return pcb


def _clear(pcb: Path, plan) -> None:
    """Every stub and via the plan adds, as KiCad's DRC would take it."""
    copper = Copper(pcb)
    for e in plan.edits:
        if isinstance(e, AddTrack):
            t = copper.candidate(e.start, e.end, e.width, e.layer, e.net)
            assert copper.blocker(t) is None, e
            copper.replace(None, copper.track_item(t))
        else:
            v = copper.via_candidate(e.at, e.width, e.drill, e.net)
            assert copper.via_blocker(v) is None, e
            copper.replace(None, copper.via_item(v))


def test_fanout_runs_each_stub_straight_out_at_its_class_sizes(tmp_path):
    """Each of R2's pads: a stub straight out along the part's axis, half
    the pad (0.3 mm) and 0.4 mm past its centre, at its net class's track
    width, ending in its class's via; all locked."""
    pcb = _board(tmp_path, _EDGE + _R2, assign={"VBUS": "Power"})
    plan = plan_fanout(pcb, ["R2"], [])
    vbus, gnd = (14_500_000, 10 * MM), (15_500_000, 10 * MM)
    out_v, out_g = (13_800_000, 10 * MM), (16_200_000, 10 * MM)
    assert plan.edits == [
        AddTrack(vbus, out_v, 300_000, "F.Cu", "VBUS", locked=True),
        AddVia(out_v, 800_000, 400_000, "VBUS", locked=True),
        AddTrack(gnd, out_g, 200_000, "F.Cu", "GND", locked=True),
        AddVia(out_g, 600_000, 300_000, "GND", locked=True),
    ]
    assert plan.added == [
        {
            "label": "R2:1",
            "net": "VBUS",
            "via": list(out_v),
            "radius": 400_000,
            "track": [*vbus, *out_v],
            "layer": "F.Cu",
            "half": 150_000,
        },
        {
            "label": "R2:2",
            "net": "GND",
            "via": list(out_g),
            "radius": 300_000,
            "track": [*gnd, *out_g],
            "layer": "F.Cu",
            "half": 100_000,
        },
    ]
    assert plan.unplaced == []
    _clear(pcb, plan)


def test_fanout_takes_a_given_width_and_via_for_every_net(tmp_path):
    pcb = _board(tmp_path, _EDGE + _R2, assign={"VBUS": "Power"})
    plan = plan_fanout(pcb, ["R2"], [], width=150_000, via_size=(500_000, None))
    assert {e.width for e in plan.edits if isinstance(e, AddTrack)} == {150_000}
    vias = {(e.width, e.drill) for e in plan.edits if isinstance(e, AddVia)}
    # The drill not given is each net's class's.
    assert vias == {(500_000, 400_000), (500_000, 300_000)}


def test_fanout_refuses_a_width_below_the_board_s_minimum(tmp_path):
    """A stub narrower than the board setup's minimum track width is one
    KiCad's DRC flags (drc_engine.cpp's board setup track_width
    constraint): refused up front, naming the minimum. A project that sets
    none has KiCad's default, 0.2 mm (board_design_settings_defaults.h)."""
    pcb = _board(tmp_path, _EDGE + _R2, rules={"min_track_width": 0.18})
    with pytest.raises(
        ForgeError, match=r"--width 0.15 mm.*minimum track width.*0.18 mm"
    ):
        plan_fanout(pcb, ["R2"], [], width=150_000)
    assert plan_fanout(pcb, ["R2"], [], width=180_000).unplaced == []
    pcb = _board(tmp_path, _EDGE + _R2, rules={"min_clearance": 0.1})
    with pytest.raises(ForgeError, match=r"0.2 mm"):
        plan_fanout(pcb, ["R2"], [], width=150_000)


def test_fanout_without_vias_only_on_the_nets_asked(tmp_path):
    pcb = _board(tmp_path, _EDGE + _R2)
    plan = plan_fanout(pcb, ["R2"], ["GND"], via=False)
    assert plan.edits == [
        AddTrack((15_500_000, 10 * MM), (16_200_000, 10 * MM), 200_000, "F.Cu",
                 "GND", locked=True),
    ]  # fmt: skip


def test_fanout_angles_a_stub_away_when_straight_out_is_taken(tmp_path):
    """Another net's track across R2's VBUS pad's way out: the stub goes on
    a diagonal instead, where KiCad's DRC would pass it and its via."""
    wall = (
        '(segment (start 13.3 9.9) (end 13.3 10.1) (width 0.2) (layer "F.Cu") (net 2)'
        ' (uuid "99999999-9999-4999-8999-999999999999"))\n'
    )
    pcb = _board(tmp_path, _EDGE + _R2 + wall)
    plan = plan_fanout(pcb, ["R2"], ["VBUS"])
    track, via = plan.edits
    assert isinstance(track, AddTrack) and isinstance(via, AddVia)
    dx, dy = track.end[0] - track.start[0], track.end[1] - track.start[1]
    assert round(math.degrees(math.atan2(abs(dy), -dx)), 3) in (22.5, 45.0)
    assert track.end == via.at and plan.unplaced == []
    _clear(pcb, plan)


def test_copper_drawn_as_a_shape_turns_a_stub_too(tmp_path):
    """A net tie's copper is a shape, not a pad or track; the old step's
    obstacle list once held only pads and tracks (dyad.ink half-b). A filled
    copper rectangle across R2's VBUS pad's way out turns the stub too."""
    shape = (
        "(gr_rect (start 13.2 9.9) (end 13.4 10.1) (stroke (width 0) (type solid))"
        ' (fill yes) (layer "F.Cu") (uuid "99999999-9999-4999-8999-999999999999"))\n'
    )
    pcb = _board(tmp_path, _EDGE + _R2 + shape)
    plan = plan_fanout(pcb, ["R2"], ["VBUS"])
    track, via = plan.edits
    assert isinstance(track, AddTrack) and isinstance(via, AddVia)
    assert track.end[1] != track.start[1] and plan.unplaced == []
    _clear(pcb, plan)


_BOX = [("13.9 9.4", "13.9 10.6"), ("13.9 9.4", "15.0 9.4"), ("13.9 10.6", "15.0 10.6")]


def test_fanout_names_what_blocks_a_pad_it_cannot_fan_out(tmp_path):
    """GND tracks boxing R2's VBUS pad in on three sides: every try is
    blocked, and the pad is reported with what blocked it."""
    box = "".join(
        f'(segment (start {a}) (end {b}) (width 0.2) (layer "F.Cu") (net 2)'
        f' (uuid "9999999{i}-9999-4999-8999-999999999999"))\n'
        for i, (a, b) in enumerate(_BOX)
    )
    pcb = _board(tmp_path, _EDGE + _R2 + box)
    plan = plan_fanout(pcb, ["R2"], ["VBUS"])
    assert plan.edits == []
    assert plan.unplaced == ["R2:1 (blocked by track of GND)"]


def test_fanout_leaves_a_pad_an_earlier_run_fanned_out(tmp_path):
    stub = (
        '(segment (start 14.5 10) (end 13.8 10) (width 0.2) (layer "F.Cu") (net 1)'
        ' (locked yes) (uuid "99999999-9999-4999-8999-999999999999"))\n'
    )
    pcb = _board(tmp_path, _EDGE + _R2 + stub)
    plan = plan_fanout(pcb, ["R2"], [])
    assert {e.net for e in only(plan.edits, (AddTrack, AddVia))} == {"GND"}
    unlocked = stub.replace(" (locked yes)", "")
    pcb = _board(tmp_path, _EDGE + _R2 + unlocked)
    assert {
        e.net for e in only(plan_fanout(pcb, ["R2"], []).edits, (AddTrack, AddVia))
    } == {"GND", "VBUS"}


def test_fanout_refuses_a_class_size_of_nothing_naming_the_net(tmp_path):
    pcb = _board(
        tmp_path, _EDGE + _R2,
        classes=[{"name": "Default", "clearance": 0.2, "track_width": 0.0,
                  "via_diameter": 0.0, "via_drill": 0.0}],
    )  # fmt: skip
    with pytest.raises(ForgeError, match="VBUS.*track width of 0.*--width"):
        plan_fanout(pcb, ["R2"], [])
    with pytest.raises(ForgeError, match="VBUS.*via of 0"):
        plan_fanout(pcb, ["R2"], [], width=200_000)
    plan = plan_fanout(pcb, ["R2"], [], width=200_000, via=False)
    assert len(plan.edits) == 2 and plan.unplaced == []


def test_a_clearance_floor_holds_copper_further_off(tmp_path):
    """A GND track 0.25 mm beside where VBUS's via would go straight out:
    the board's 0.2 mm lets it be, a 0.3 mm floor sends it elsewhere."""
    near = (
        '(segment (start 13.15 8) (end 13.15 12) (width 0.2) (layer "F.Cu") (net 2)'
        ' (uuid "99999999-9999-4999-8999-999999999999"))\n'
    )
    pcb = _board(tmp_path, _EDGE + _R2 + near)
    straight = (13_800_000, 10 * MM)
    via = plan_fanout(pcb, ["R2"], ["VBUS"]).edits[1]
    floored = plan_fanout(pcb, ["R2"], ["VBUS"], floor_nm=300_000).edits[1]
    assert isinstance(via, AddVia) and isinstance(floored, AddVia)
    assert via.at == straight
    assert floored.at != straight


def _pour(layer: str) -> str:
    return (
        f'(zone (net 1) (net_name "VBUS") (layer "{layer}") (name "kforge:pour:VBUS")'
        ' (uuid "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")'
        " (polygon (pts (xy 5 8) (xy 9 8) (xy 9 12) (xy 5 12))))\n"
    )


def test_fanout_to_pour_joins_a_pad_to_its_pour_on_another_layer(tmp_path):
    """R2's VBUS pad, 5.5 mm from a VBUS pour on B.Cu: a lead out, then on
    to the nearest point inside the pour, as far in as the via's ring,
    with a via there."""
    pcb = _board(tmp_path, _EDGE + _R2 + _pour("B.Cu"))
    plan = plan_fanout(pcb, ["R2"], ["VBUS"], to_pour=True, reach_mm=6.0)
    *tracks, via = plan.edits
    assert isinstance(via, AddVia) and via.net == "VBUS"
    tracks = only(tracks, AddTrack)
    assert tracks[0].start == (14_500_000, 10 * MM) and tracks[-1].end == via.at
    # Inside the pour by the ring's radius and 0.05 mm, on a 0.1 mm grid.
    assert via.at[0] <= 9 * MM - 300_000 - 50_000
    assert plan.unplaced == []
    _clear(pcb, plan)


def test_fanout_to_pour_on_the_pads_own_layer_needs_no_via(tmp_path):
    pcb = _board(tmp_path, _EDGE + _R2 + _pour("F.Cu"))
    plan = plan_fanout(pcb, ["R2"], ["VBUS"], to_pour=True, reach_mm=6.0)
    assert plan.edits and all(isinstance(e, AddTrack) for e in plan.edits)
    assert plan.unplaced == []


def test_fanout_to_pour_says_why_it_cannot(tmp_path):
    pcb = _board(tmp_path, _EDGE + _R2)
    plan = plan_fanout(pcb, ["R2"], ["VBUS"], to_pour=True)
    assert plan.unplaced == ["R2:1 (no pour of its net)"]
    pcb = _board(tmp_path, _EDGE + _R2 + _pour("B.Cu"))
    plan = plan_fanout(pcb, ["R2"], ["VBUS"], to_pour=True, reach_mm=3.0)
    assert plan.unplaced == ["R2:1 (its pour is more than 3.0 mm away)"]
