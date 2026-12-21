"""kforge.board.connection_width: the necks the board steps decide on, found
by kforge, with KiCad's DRC only as the cross-check.

KiCad's connection_width finding names the items near a neck in an order
that changes from run to run, so a step that went by the items it names
kept or took out different copper on the same board (ICARUS rev A widen:
one run in five left a track at 0.45 mm where the others had 0.5). The
neck itself, its net, layer and width, does not change."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board import connection_width as cw
from kforge.board.clearance import Copper

MM = 1_000_000


def _board(tmp_path: Path, body: str, rules: dict | None = None, dru: str = "") -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
        "  (general (thickness 1.6))\n"
        '  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
        '  (net 0 "") (net 1 "VBUS") (net 2 "GND")\n'
        "  (gr_rect (start 0 0) (end 30 30) (stroke (width 0.05) (type solid))"
        ' (fill no) (layer "Edge.Cuts") (uuid "e0000000-0000-4000-8000-000000000000"))\n'
        + body
        + ")\n"
    )
    pro = {
        "board": {
            "design_settings": {
                "rules": {"min_clearance": 0.1, "min_connection": 0.1, **(rules or {})}
            }
        },
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]},
    }
    (tmp_path / "b.kicad_pro").write_text(json.dumps(pro))
    if dru:
        (tmp_path / "b.kicad_dru").write_text("(version 1)\n" + dru)
    return pcb


# A 1 mm square GND pad at (10, 10): its corner is at (10.5, 10.5).
_PAD = """
(footprint "TP" (layer "F.Cu") (at 10 10)
  (property "Reference" "TP1" (at 0 0) (layer "F.SilkS") (hide yes))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu")
    (net 2 "GND") (uuid "44444444-4444-4444-8444-444444444444")))
"""

# A 0.25 mm GND track on the diagonal past that corner, its centre line
# 0.1 mm from it: it laps 0.025 mm over the corner, a join some 0.05 mm
# across, as dyad.ink main's J5:9 join passed J5:10's corner.
_OFF = round(0.1 * math.sqrt(2) * MM)
_GRAZE = ((12 * MM + _OFF, 9 * MM), (9 * MM + _OFF, 12 * MM), 250_000)


def _track(a, b, width, net=2, uuid="66666666-6666-4666-8666-666666666666") -> str:
    return (
        f"(segment (start {a[0] / MM} {a[1] / MM}) (end {b[0] / MM} {b[1] / MM})"
        f' (width {width / MM}) (layer "F.Cu") (net {net}) (uuid "{uuid}"))\n'
    )


# --- the board's minimum


def test_min_width_is_the_board_s_min_connection(tmp_path):
    assert cw.min_width(_board(tmp_path, "")) == 100_000


def test_min_width_is_none_where_kicad_ignores_connection_width(tmp_path):
    pcb = _board(tmp_path, "")
    pro = json.loads(pcb.with_suffix(".kicad_pro").read_text())
    pro["board"]["design_settings"]["rule_severities"] = {"connection_width": "ignore"}
    pcb.with_suffix(".kicad_pro").write_text(json.dumps(pro))
    assert cw.min_width(pcb) == 0


def test_a_custom_connection_width_rule_is_refused(tmp_path):
    """Which of two minimums a neck falls under is the rules engine's call;
    kforge does not guess it."""
    dru = '(rule "wide" (condition "A.NetName == \'GND\'") (constraint connection_width (min 0.3mm)))\n'
    pcb = _board(tmp_path, "", dru=dru)
    with pytest.raises(ForgeError, match="connection_width rule"):
        cw.min_width(pcb)


def test_a_comment_naming_connection_width_is_not_a_rule(tmp_path):
    pcb = _board(tmp_path, "", dru="# connection_width is pairwise, so no rule\n")
    assert cw.min_width(pcb) == 100_000


# --- what is new, and what made it


def _neck(net="GND", layer="F.Cu", a=(0, 0), b=(50_000, 0)) -> cw.BoardNeck:
    return cw.BoardNeck(net, layer, a, b)


def _found(*necks, pairs=()) -> cw.Found:
    return cw.Found(list(necks), set(necks) | set(pairs))


def test_a_neck_on_the_board_before_is_not_new_but_another_is():
    old = _neck()
    other = _neck(a=(5 * MM, 0), b=(5 * MM + 50_000, 0))
    assert cw.new_necks(_found(old, other), _found(old)) == [other]


def test_a_neck_the_search_could_have_reported_before_is_not_new():
    """Of a crowd of necks the search reports a few, which depend on where
    the outline starts: a step that moves the start elsewhere has not made
    the one now reported, whose ends were a pair before."""
    old, crowded = _neck(), _neck(a=(0, 10_000), b=(40_000, 10_000))
    assert cw.new_necks(_found(crowded), _found(old, pairs=[crowded])) == []


def test_a_neck_whose_ends_were_on_the_outline_before_is_not_new():
    """ICARUS rev A, KiCad 11: a widen far from GND's copper on In2.Cu moves
    where the outline's fracture bridge runs, and a neck crossing it is
    found after only. Its ends were on the outline before, so the copper
    there is as it was: the step did not make it."""
    data = json.loads(
        (Path(__file__).parent / "fixtures/board/necks-bridge.json").read_text()
    )
    limit = cw.flag_width(data["min_nm"], data["max_error_nm"])
    before = cw.found_in("GND", "In2.Cu", [data["before"]], limit)
    after = cw.found_in("GND", "In2.Cu", [data["after"]], limit)
    bridge = [n for n in after.necks if n not in before.pairs]
    assert [round(n.width) for n in bridge] == [46402]
    assert cw.new_necks(after, before) == []


def test_an_end_off_the_old_outline_by_more_than_rounding_is_new():
    """Two readers of the same copper round each coordinate to a whole nm,
    so a point can be up to 1.4 nm off; any more is copper that moved."""
    edge = [(0, 0), (1 * MM, 0), (1 * MM, 1 * MM), (0, 1 * MM)]
    before = cw.Found([], set(), {("GND", "F.Cu"): [edge]})
    on = _neck(a=(0, 500_000), b=(1 * MM - 2, 500_000))
    off = _neck(a=(0, 500_000), b=(1 * MM - 3, 500_000))
    assert cw.new_necks(_found(on, off), before) == [off]


def test_near_reaches_a_via_or_track_on_the_neck_s_layer():
    n = _neck(a=(0, 0), b=(50_000, 0))
    via = {"via": [0, 400_000], "radius": 200_000, "track": None}
    assert cw.near(via, n, 200_000)
    assert not cw.near(via, n, 199_000)
    track = {"via": None, "track": [0, 300_000, 5 * MM, 300_000], "half": 100_000}
    assert cw.near(track | {"layer": "F.Cu"}, n, 200_000)
    assert not cw.near(track | {"layer": "B.Cu"}, n, 200_000)


def test_kicad_names_a_via_within_the_minimum_of_the_neck_s_midpoint():
    """BOARD_ITEM::HitTest( location, aMinWidth ): every item that close is
    one the finding names, whichever two kicad-cli lists."""
    n = _neck(a=(0, 0), b=(50_000, 0))
    assert cw.names_via((25_000, 300_000), 200_000, n, 100_000)
    assert not cw.names_via((25_000, 301_000), 200_000, n, 100_000)


# --- the cross-check


def _finding(net: str, layer: str, actual: str) -> dict:
    return {
        "type": "connection_width",
        "description": "Copper connection too narrow (board setup constraints "
        f"minimum connection width 0.1000 mm; actual {actual} mm) ({layer})",
        "items": [
            {"description": f"Track [{net}] on {layer}", "pos": {"x": 1, "y": 1}}
        ],
    }


def test_a_drc_neck_kforge_found_is_explained_by_net_layer_and_width():
    n = _neck(a=(0, 0), b=(66_800, 0))
    assert cw.unexplained([_finding("GND", "F.Cu", "0.0668")], _found(n), {}) == []


def test_a_drc_neck_on_a_layer_s_own_name_is_matched_to_its_copper_layer():
    n = _neck(layer="In1.Cu", a=(0, 0), b=(66_800, 0))
    aliases = {"In1.Cu": "In1.Cu", "PWR": "In1.Cu"}
    assert cw.unexplained([_finding("GND", "PWR", "0.0668")], _found(n), aliases) == []


def test_a_drc_neck_another_start_would_report_is_explained():
    """KiCad reported 0.0183 twice and 0.0267 in one run of twelve on
    ICARUS rev A, where kforge reports 0.0183, 0.0267 and 0.0464: each is
    a pair kforge's search could report."""
    n = _neck(a=(0, 0), b=(18_300, 0))
    twin = _neck(a=(0, 5_000), b=(18_300, 5_000))
    twice = [_finding("GND", "F.Cu", "0.0183")] * 2
    assert cw.unexplained(twice, _found(n, pairs=[twin]), {}) == []


def test_a_drc_neck_kforge_did_not_find_is_unexplained():
    n = _neck(a=(0, 0), b=(66_800, 0))
    other = _finding("GND", "F.Cu", "0.0500")
    assert cw.unexplained([other], _found(n), {}) == ["GND on F.Cu, 0.0500 mm wide"]
    elsewhere = _finding("VBUS", "F.Cu", "0.0668")
    assert cw.unexplained([elsewhere], _found(n), {}) == [
        "VBUS on F.Cu, 0.0668 mm wide"
    ]


# --- up front


def test_a_track_grazing_a_pad_of_its_own_net_makes_a_neck(tmp_path):
    local = cw.Local(Copper(_board(tmp_path, _PAD)))
    assert local.made("GND", "F.Cu", [{"track": _GRAZE}])


def test_a_track_into_a_pad_or_clear_of_it_makes_none(tmp_path):
    local = cw.Local(Copper(_board(tmp_path, _PAD)))
    into = ((14 * MM, 10 * MM), (10 * MM, 10 * MM), 250_000)
    assert not local.made("GND", "F.Cu", [{"track": into}])
    clear = ((12 * MM + 4 * _OFF, 9 * MM), (9 * MM + 4 * _OFF, 12 * MM), 250_000)
    assert not local.made("GND", "F.Cu", [{"track": clear}])
    # Another net's pad is not this net's copper: that is a clearance.
    assert not local.made("VBUS", "F.Cu", [{"track": _GRAZE}])


def test_a_via_grazing_a_pad_of_its_own_net_makes_a_neck(tmp_path):
    local = cw.Local(Copper(_board(tmp_path, _PAD)))
    # A 0.6 mm via whose ring laps 0.02 mm over the pad's corner.
    d = round((0.3 - 0.02) / math.sqrt(2) * MM)
    at = (10_500_000 + d, 10_500_000 + d)
    assert local.made("GND", "F.Cu", [{"via": (at, 600_000)}])
    assert not local.made("GND", "F.Cu", [{"via": ((10 * MM, 10 * MM), 600_000)}])


def test_the_board_s_minimum_of_none_checks_nothing(tmp_path):
    pcb = _board(tmp_path, _PAD, rules={"min_connection": 0.0})
    assert not cw.Local(Copper(pcb)).made("GND", "F.Cu", [{"track": _GRAZE}])


@pytest.mark.kicad
def test_kicad_finds_the_neck_kforge_predicts_and_kforge_finds_it_too(tmp_path):
    """The grazing track, put on the board: KiCad's DRC reports the neck,
    kforge's own search after the fact finds the same one, and the
    cross-check is satisfied."""
    from kforge.board import kicad_python
    from kforge.board.copper import _Board
    from kforge.kicad import drc_json

    try:
        kicad_python()
    except ForgeError:
        pytest.skip("no Python with pcbnew")
    a, b, w = _GRAZE
    pcb = _board(tmp_path, _PAD + _track(a, b, w))
    report = drc_json(pcb)
    drc = [v for v in report["violations"] if v["type"] == "connection_width"]
    assert len(drc) == 1
    found = cw.necks(pcb, {"GND"})
    assert len(found.necks) == 1 and found.necks[0].width < 100_000
    assert cw.unexplained(report["violations"], found, _Board(pcb).aliases) == []
    # Its ends are on the track's edge, as KiCad draws it (the arc error
    # outside, both ways).
    track = {"track": [*a, *b], "half": w // 2, "layer": "F.Cu"}
    assert cw.near(track, found.necks[0], 2 * 5000)
