"""board join's decisions (kforge.board.join_plan), made on kforge's own
reading of the board with no KiCad."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board.edits import AddTrack
from kforge.board.join_plan import plan_join

MM = 1_000_000


def _part(ref: str, x: float, y: float, rot: float, nets: list[str]) -> str:
    """A part with pads 1..n 1 mm apart down its own y axis, on nets."""
    pads = "".join(
        f'  (pad "{i + 1}" smd rect (at 0 {i}) (size 0.6 0.6) (layers "F.Cu")'
        f' (net {_NETS.index(n) + 1} "{n}"))\n'
        for i, n in enumerate(nets)
    )
    return (
        f'(footprint "Conn" (layer "F.Cu") (at {x} {y} {rot})\n'
        f'  (property "Reference" "{ref}" (at 0 0) (layer "F.SilkS"))\n{pads})\n'
    )


_NETS = ["A", "B", "C"]


def _board(tmp_path: Path, body: str, rules=None, classes=None) -> Path:
    pcb = tmp_path / "b.kicad_pcb"
    nets = "".join(f'(net {i + 1} "{n}") ' for i, n in enumerate(_NETS))
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
        '  (layers (0 "F.Cu" signal "Top") (2 "B.Cu" signal))\n'
        f'  (net 0 "") {nets}\n' + body + ")\n"
    )
    pro = {
        "board": {"design_settings": {"rules": rules or {"min_track_width": 0.1}}},
        "net_settings": {
            "classes": classes
            or [{"name": "Default", "clearance": 0.2, "track_width": 0.3}],
        },
    }
    (tmp_path / "b.kicad_pro").write_text(json.dumps(pro))
    return pcb


def test_join_runs_out_of_each_pad_then_across_mirrored(tmp_path):
    """J2 faces J1 (turned 180), so its pad 1 sits where J1's pad 3 lines
    up: mirror joins 1 to 3, 2 to 2, 3 to 1, each out 1 mm along its
    part's axis towards the other, then across."""
    body = _part("J1", 5, 5, 0, ["A", "B", "C"]) + _part(
        "J2", 15, 7, 180, ["C", "B", "A"]
    )
    pcb = _board(tmp_path, body)
    edits = plan_join(pcb, "J1", "J2", mirror=True, lead=MM, width=250_000)
    first = [
        AddTrack((5 * MM, 5 * MM), (6 * MM, 5 * MM), 250_000, "F.Cu", "A"),
        AddTrack((6 * MM, 5 * MM), (14 * MM, 5 * MM), 250_000, "F.Cu", "A"),
        AddTrack((14 * MM, 5 * MM), (15 * MM, 5 * MM), 250_000, "F.Cu", "A"),
    ]
    assert edits[:3] == first and len(edits) == 9
    assert {e.net for e in edits[3:6]} == {"B"} and {e.net for e in edits[6:]} == {"C"}
    assert not any(e.locked for e in edits)


def test_a_lead_leaves_along_its_part_even_with_the_parts_offset(tmp_path):
    """J2 1.5 mm lower than a straight line: each lead still runs level out
    of its pad, and only the middle run slopes (dyad.ink's hinge flex)."""
    body = _part("J1", 5, 5, 0, ["A", "B", "C"]) + _part(
        "J2", 15, 8.5, 180, ["C", "B", "A"]
    )
    pcb = _board(tmp_path, body)
    edits = plan_join(pcb, "J1", "J2", mirror=True, lead=3 * MM, width=250_000)
    leads = [e for i, e in enumerate(edits) if i % 3 != 1]
    assert all(e.start[1] == e.end[1] for e in leads)
    assert all(abs(e.end[0] - e.start[0]) == 3 * MM for e in leads)


def test_join_takes_each_net_s_class_width_unless_given(tmp_path):
    body = _part("J1", 5, 5, 0, ["A"]) + _part("J2", 15, 5, 180, ["A"])
    pcb = _board(tmp_path, body)
    assert {e.width for e in plan_join(pcb, "J1", "J2")} == {300_000}
    assert {e.width for e in plan_join(pcb, "J1", "J2", width=150_000)} == {150_000}


def test_join_refuses_a_width_under_the_board_s_minimum_or_a_class_of_nothing(tmp_path):
    body = _part("J1", 5, 5, 0, ["A"]) + _part("J2", 15, 5, 180, ["A"])
    pcb = _board(tmp_path, body, rules={"min_track_width": 0.2})
    with pytest.raises(
        ForgeError, match=r"--width 0.15 mm.*minimum track width, 0.2 mm"
    ):
        plan_join(pcb, "J1", "J2", width=150_000)
    pcb = _board(
        tmp_path,
        body,
        classes=[{"name": "Default", "clearance": 0.2, "track_width": 0}],
    )
    with pytest.raises(ForgeError, match="A's net class gives a track width of 0 mm"):
        plan_join(pcb, "J1", "J2")


def test_join_draws_only_the_pads_asked_and_refuses_one_the_part_lacks(tmp_path):
    body = _part("J1", 5, 5, 0, ["A", "B", "C"]) + _part(
        "J2", 15, 7, 180, ["C", "B", "A"]
    )
    pcb = _board(tmp_path, body)
    edits = plan_join(pcb, "J1", "J2", mirror=True, width=250_000, pads=["2"])
    assert [e.net for e in edits] == ["B"] * 3
    for bad in ("9", "x"):
        with pytest.raises(ForgeError, match=f"J1 has no pad {bad}"):
            plan_join(pcb, "J1", "J2", mirror=True, pads=[bad])


def test_join_refuses_a_pair_on_two_nets_and_parts_unlike(tmp_path):
    body = _part("J1", 5, 5, 0, ["A", "B", "C"]) + _part(
        "J2", 15, 7, 180, ["C", "B", "A"]
    )
    pcb = _board(tmp_path, body)
    with pytest.raises(ForgeError, match="J1:1 is on A but J2:1 is on C"):
        plan_join(pcb, "J1", "J2")
    body = _part("J1", 5, 5, 0, ["A", "B"]) + _part("J2", 15, 7, 180, ["A"])
    with pytest.raises(ForgeError, match="J1 and J2 have different numbered pads"):
        plan_join(_board(tmp_path, body), "J1", "J2")


def test_join_refuses_parts_on_one_spot(tmp_path):
    body = _part("J1", 5, 5, 0, ["A"]) + _part("J2", 5, 5, 180, ["A"])
    with pytest.raises(ForgeError, match="J1 and J2 are on the same spot"):
        plan_join(_board(tmp_path, body), "J1", "J2")


def test_join_takes_a_layer_by_either_name_and_refuses_one_the_board_lacks(tmp_path):
    body = _part("J1", 5, 5, 0, ["A"]) + _part("J2", 15, 5, 180, ["A"])
    pcb = _board(tmp_path, body)
    assert {e.layer for e in plan_join(pcb, "J1", "J2", layer="Top")} == {"F.Cu"}
    with pytest.raises(ForgeError, match="no copper layer In1.Cu"):
        plan_join(pcb, "J1", "J2", layer="In1.Cu")
