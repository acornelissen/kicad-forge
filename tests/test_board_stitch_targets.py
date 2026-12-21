"""board stitch finds its targets in kforge's own reading of the board.

KiCad's DRC names either end of a missing connection, and lists them in
another order, from run to run; stitch took its targets from that list,
so the same board gave different boards (MRBP with its GND vias taken
out: 5, 6 and 5 targets over three runs). These tests run stitch with a
DRC report of kforge's making and need no KiCad.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import kforge.board
import kforge.kicad
from kforge import ForgeError
from kforge.board.clearance import Copper
from kforge.board.connectivity import check_against_drc, clusters
from kforge.board.edits import AddTrack, SetTrack

_HEAD = (
    '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
    '  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
    '  (net 0 "") (net 1 "VBUS") (net 2 "GND")\n'
    "(gr_rect (start 0 0) (end 30 20) (stroke (width 0.05) (type default))"
    ' (fill no) (layer "Edge.Cuts") (uuid "33333333-3333-4333-8333-333333333333"))\n'
)


def _resistor(ref: str, x: float, y: float, n: int) -> str:
    return f"""
(footprint "R_0402" (layer "F.Cu") (at {x} {y})
  (property "Reference" "{ref}" (at 0 0) (layer "F.SilkS") (hide yes))
  (pad "1" smd roundrect (at -0.5 0) (size 0.6 0.5) (layers "F.Cu") (roundrect_rratio 0.25)
    (net 1 "VBUS") (uuid "{n}1{n}1{n}1{n}1-0000-4000-8000-000000000001"))
  (pad "2" smd roundrect (at 0.5 0) (size 0.6 0.5) (layers "F.Cu") (roundrect_rratio 0.25)
    (net 2 "GND") (uuid "{n}2{n}2{n}2{n}2-0000-4000-8000-000000000002")))
"""


# The plane: a GND pour on B.Cu, filled, with a via in it. Stranded: R2's
# GND pad and the track leading off it, and R3's GND pad alone.
_PLANE = (
    '(zone (net 2) (net_name "GND") (layer "B.Cu")'
    ' (uuid "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")'
    " (polygon (pts (xy 1 1) (xy 29 1) (xy 29 19) (xy 1 19)))"
    ' (filled_polygon (layer "B.Cu") (pts (xy 1 1) (xy 29 1) (xy 29 19) (xy 1 19))))\n'
    '(via (at 3 3) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2)'
    ' (uuid "99999999-9999-4999-8999-999999999999"))\n'
)
_TAIL = (
    '(segment (start 15.5 10) (end 18 10) (width 0.25) (layer "F.Cu") (net 2)'
    ' (uuid "22222222-2222-4222-8222-222222222222"))\n'
)
_BODY = _PLANE + _resistor("R2", 15, 10, 7) + _TAIL + _resistor("R3", 8, 15, 6)

_VIA = {
    "description": "Via [GND] on F.Cu - B.Cu",
    "pos": {"x": 3.0, "y": 3.0},
    "uuid": "99999999-9999-4999-8999-999999999999",
}
_ZONE = {
    "description": "Zone [GND] on B.Cu",
    "pos": {"x": 1.0, "y": 1.0},
    "uuid": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
}
_R2 = {
    "description": "Pad 2 [GND] of R2 on F.Cu",
    "pos": {"x": 15.5, "y": 10.0},
    "uuid": "72727272-0000-4000-8000-000000000002",
}
_TRACK = {
    "description": "Track [GND] on F.Cu, length 2.5000 mm",
    "pos": {"x": 18.0, "y": 10.0},
    "uuid": "22222222-2222-4222-8222-222222222222",
}
_R3 = {
    "description": "Pad 2 [GND] of R3 on F.Cu",
    "pos": {"x": 8.5, "y": 15.0},
    "uuid": "62626262-0000-4000-8000-000000000002",
}


def _report(*pairs) -> dict:
    return {
        "violations": [],
        "unconnected_items": [
            {"type": "unconnected_items", "items": list(p)} for p in pairs
        ],
    }


def _write(tmp_path: Path, body: str) -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_HEAD + body + ")\n")
    pro = {
        "board": {"design_settings": {"rules": {"min_clearance": 0.1}}},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]},
    }
    (tmp_path / "b.kicad_pro").write_text(json.dumps(pro))
    return pcb


def _stitch(monkeypatch, pcb: Path, report: dict) -> list:
    """The edits stitch hands its backend, with DRC answering `report`."""
    applied: list = []
    monkeypatch.setattr(kforge.kicad, "drc_json", lambda p, **k: report)
    monkeypatch.setattr(
        kforge.board, "_run", lambda payload, mode: applied.append(payload["edits"])
    )
    monkeypatch.setattr(kforge.board, "refill_zones", lambda p: None)
    kforge.board.stitch(pcb, ["GND"], via_pad_mm=0.6, via_drill_mm=0.3, track_mm=0.25)
    return applied


def test_stitch_makes_the_same_edits_whichever_end_and_order_drc_gives(
    tmp_path, monkeypatch
):
    pcb = _write(tmp_path, _BODY)
    one = _stitch(monkeypatch, pcb, _report((_VIA, _R2), (_ZONE, _R3)))
    two = _stitch(monkeypatch, pcb, _report((_R3, _VIA), (_TRACK, _ZONE)))
    assert one and one == two


def test_stitch_joins_each_stranded_cluster_once_from_its_first_pad(
    tmp_path, monkeypatch
):
    """One via for R2's pad and its track, one for R3's pad: each a group
    of its own, R2's first, as the board file has them."""
    pcb = _write(tmp_path, _BODY)
    (edits,) = _stitch(monkeypatch, pcb, _report((_VIA, _R2), (_ZONE, _R3)))
    vias = [e for e in edits if e["op"] == "add_via"]
    assert len(vias) == 2
    tracks = [e for e in edits if e["op"] == "add_track"]
    assert tracks[0]["start"] == [15_500_000, 10_000_000]
    assert tracks[1]["start"] == [8_500_000, 15_000_000]


def test_kforge_reads_the_joins_kicad_does(tmp_path):
    """The via joins the pour; R2's pad joins its track; R3's pad is alone."""
    found = clusters(Copper(_write(tmp_path, _BODY)), ["GND"])["GND"]
    assert sorted((sorted(i.name for i in c.items), len(c.islands)) for c in found) == [
        (["R2:2", "track of GND"], 0),
        (["R3:2"], 0),
        (["via of GND"], 1),
    ]
    assert all(c.in_ratsnest for c in found)


def test_a_pour_island_alone_is_no_part_of_the_ratsnest(tmp_path):
    """connectivity_data.cpp leaves out a cluster that is one fill island
    alone: without its via the pour is no cluster DRC would report."""
    via = _PLANE[_PLANE.index("(via") :]
    found = clusters(Copper(_write(tmp_path, _BODY.replace(via, ""))), ["GND"])["GND"]
    assert [(len(c.items), len(c.islands), c.in_ratsnest) for c in found] == [
        (2, 0, True),
        (1, 0, True),
        (0, 1, False),
    ]


def test_stitch_refuses_when_drc_counts_other_missing_connections(
    tmp_path, monkeypatch
):
    pcb = _write(tmp_path, _BODY)
    with pytest.raises(ForgeError, match="1 missing connection.*kforge 2"):
        _stitch(monkeypatch, pcb, _report((_VIA, _R2)))


def test_stitch_refuses_when_drc_finds_apart_what_kforge_finds_joined(tmp_path):
    """R2's pad and its own track named as two ends of one missing
    connection: kforge would be guessing."""
    pcb = _write(tmp_path, _BODY)
    found = clusters(Copper(pcb), ["GND"])
    with pytest.raises(ForgeError, match="finds them joined"):
        check_against_drc(found, _report((_R2, _TRACK), (_ZONE, _R3)), 499)


def test_a_report_at_its_cap_may_hold_fewer_missing_connections(tmp_path):
    pcb = _write(tmp_path, _BODY)
    found = clusters(Copper(pcb), ["GND"])
    check_against_drc(found, _report((_VIA, _R2)), 1)
    with pytest.raises(ForgeError):
        check_against_drc(found, _report((_VIA, _R2)), 499)


def test_a_net_in_one_piece_has_nothing_stranded(tmp_path):
    """A net with no pour and all its copper joined needs no via."""
    from kforge.board.stitch_plan import stranded

    pcb = _write(tmp_path, _resistor("R2", 15, 10, 7) + _TAIL)
    assert stranded(pcb, ["GND"])[0] == []


def test_with_no_pour_every_cluster_is_stranded(tmp_path):
    """No cluster is the plane: a via from each, where the plane is a pour
    on another layer kicad-cli fills once they are there."""
    from kforge.board.stitch_plan import stranded

    pcb = _write(
        tmp_path, _resistor("R2", 15, 10, 7) + _TAIL + _resistor("R3", 8, 15, 6)
    )
    assert [t["ref"] for t in stranded(pcb, ["GND"])[0]] == ["R2", "R3"]


def test_a_pour_nothing_reaches_is_still_the_plane(tmp_path):
    """A plane's pour with no via yet is an island no ratsnest holds, so
    DRC reports nothing; R2, in one piece, is stranded from it all the same."""
    from kforge.board.stitch_plan import stranded

    via = _PLANE[_PLANE.index("(via") :]
    pcb = _write(tmp_path, _PLANE.replace(via, "") + _resistor("R2", 15, 10, 7) + _TAIL)
    assert [t["ref"] for t in stranded(pcb, ["GND"])[0]] == ["R2"]


_SHIELD = """
(footprint "USB_C" (layer "F.Cu") (at 15 10)
  (property "Reference" "J1" (at 0 0) (layer "F.SilkS") (hide yes))
  (pad "0" smd rect (at -6 0) (size 1 1) (layers "F.Cu") (net 2 "GND")
    (uuid "50505050-0000-4000-8000-000000000001"))
  (pad "0" smd rect (at 6 0) (size 1 1) (layers "F.Cu") (net 2 "GND")
    (uuid "50505050-0000-4000-8000-000000000002")))
"""


def test_each_stranded_pad_is_stitched_even_where_two_share_a_number(tmp_path):
    """A connector's two shield pads, both "0", each stranded on its own:
    each gets its own via, not the first pad two."""
    from kforge.board.stitch_plan import plan_stitch, stranded

    pcb = _write(tmp_path, _PLANE + _SHIELD)
    targets, _ = stranded(pcb, ["GND"])
    plan = plan_stitch(pcb, targets, (600_000, 300_000), 250_000, 3_000_000, 0)
    starts = sorted(e.start for e in plan.edits if isinstance(e, (AddTrack, SetTrack)))
    assert starts == [(9_000_000, 10_000_000), (21_000_000, 10_000_000)]


# R2's GND pad with a via of its own beside it that reaches no pour: a
# track to that via joins nothing.
_OWN_VIA = (
    '(segment (start 15.5 10) (end 17 10) (width 0.25) (layer "F.Cu") (net 2)'
    ' (uuid "22222222-2222-4222-8222-222222222222"))\n'
    '(via (at 17 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2)'
    ' (uuid "44444444-4444-4444-8444-444444444444"))\n'
)
_SMALL_PLANE = (
    '(zone (net 2) (net_name "GND") (layer "B.Cu")'
    ' (uuid "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")'
    " (polygon (pts (xy 1 1) (xy 8 1) (xy 8 8) (xy 1 8)))"
    ' (filled_polygon (layer "B.Cu") (pts (xy 1 1) (xy 8 1) (xy 8 8) (xy 1 8))))\n'
    '(via (at 3 3) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2)'
    ' (uuid "99999999-9999-4999-8999-999999999999"))\n'
)


def test_stitch_joins_a_cluster_to_copper_beyond_it(tmp_path):
    """The stranded cluster's own via is no way to the plane: a new via."""
    from kforge.board.edits import AddVia
    from kforge.board.stitch_plan import plan_stitch, stranded

    pcb = _write(tmp_path, _SMALL_PLANE + _resistor("R2", 15, 10, 7) + _OWN_VIA)
    targets, _ = stranded(pcb, ["GND"])
    plan = plan_stitch(pcb, targets, (600_000, 300_000), 250_000, 3_000_000, 0)
    assert any(isinstance(e, AddVia) for e in plan.edits), plan.edits
    assert plan.unplaced == []


def _box(x0: float, y0: float, x1: float, y1: float) -> str:
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    return "".join(
        f"(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width 0.25)"
        f' (layer "F.Cu") (net 1) (uuid "0000000{k}-0000-4000-8000-00000000000{k}"))\n'
        for k, (a, b) in enumerate(zip(corners, corners[1:] + corners[:1]))
    )


# R2's GND pad boxed in by VBUS on F.Cu, its cluster leaving the box by a
# via and a B.Cu track to open board.
_BOXED = (
    _box(13.9, 9.3, 16.7, 10.7)
    + '(segment (start 15.5 10) (end 16.15 10) (width 0.25) (layer "F.Cu") (net 2)'
    ' (uuid "22222222-2222-4222-8222-222222222222"))\n'
    '(via (at 16.15 10) (size 0.4) (drill 0.2) (layers "F.Cu" "B.Cu") (net 2)'
    ' (uuid "44444444-4444-4444-8444-444444444444"))\n'
    '(segment (start 16.15 10) (end 22 15) (width 0.25) (layer "B.Cu") (net 2)'
    ' (uuid "55555555-5555-4555-8555-555555555555"))\n'
)


def test_stitch_tries_a_cluster_s_other_ends_when_its_first_is_boxed_in(tmp_path):
    from kforge.board.stitch_plan import plan_stitch, stranded

    pcb = _write(tmp_path, _SMALL_PLANE + _resistor("R2", 15, 10, 7) + _BOXED)
    (target,) = stranded(pcb, ["GND"])[0]
    reach = 1_000_000
    alone = plan_stitch(
        pcb, [{**target, "then": []}], (600_000, 300_000), 250_000, reach, 0
    )
    assert alone.unplaced == ["R2:2"]  # the fixture boxes the pad in
    plan = plan_stitch(pcb, [target], (600_000, 300_000), 250_000, reach, 0)
    assert plan.unplaced == []
    (group,) = plan.added
    assert group["label"] == "R2:2" and group["via"] is not None


def test_the_plane_is_a_pour_the_ratsnest_holds_before_one_it_does_not(tmp_path):
    """R2's pad on a small F.Cu pour; a larger B.Cu pour nothing reaches.
    The pad's pour is the plane, as KiCad's DRC sees the net whole."""
    from kforge.board.stitch_plan import stranded

    front = (
        '(zone (net 2) (net_name "GND") (layer "F.Cu")'
        ' (uuid "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")'
        " (polygon (pts (xy 14 9) (xy 17 9) (xy 17 11) (xy 14 11)))"
        ' (filled_polygon (layer "F.Cu") (pts (xy 15.2 9.5) (xy 17 9.5)'
        " (xy 17 10.5) (xy 15.2 10.5))))\n"
    )
    via = _PLANE[_PLANE.index("(via") :]
    pcb = _write(tmp_path, _PLANE.replace(via, "") + front + _resistor("R2", 15, 10, 7))
    assert stranded(pcb, ["GND"])[0] == []
