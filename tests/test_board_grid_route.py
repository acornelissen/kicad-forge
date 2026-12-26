"""board route --engine grid (kforge.board.grid_router): a negotiated grid
router for small dense boards, checked on a small board written here and
held to kforge's own reading of KiCad's DRC (kforge.board.clearance), with
no KiCad."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board.clearance import Copper
from kforge.board.connectivity import clusters
from kforge.board.grid_router import (
    MAX_CELLS,
    GridConfig,
    _NetRun,
    _Router,
    grid_config,
    plan_grid_route,
)

MM = 1_000_000
RULES = {
    "min_clearance": 0.1,
    "min_hole_clearance": 0.2,
    "min_hole_to_hole": 0.25,
    "min_copper_edge_clearance": 0.3,
    "min_track_width": 0.1,
    "min_through_hole_diameter": 0.2,
    "min_via_diameter": 0.45,
}
DEFAULT = {
    "name": "Default", "clearance": 0.15, "track_width": 0.15,
    "via_diameter": 0.45, "via_drill": 0.2, "priority": 2147483647,
}  # fmt: skip


def _pad(num: str, x: float, y: float, net: tuple[int, str], layer: str, uid: int):
    return (
        f'  (pad "{num}" smd rect (at {x} {y}) (size 0.8 0.4) (layers "{layer}")'
        f' (net {net[0]} "{net[1]}") (uuid "00000000-0000-4000-8000-{uid:012d}"))\n'
    )


def _th(ref: str, x: float, y: float, net: tuple[int, str], uid: int) -> str:
    return (
        f'(footprint "TP" (layer "F.Cu") (at {x} {y})\n'
        f'  (property "Reference" "{ref}" (at 0 0) (layer "F.SilkS") (hide yes))\n'
        f'  (pad "1" thru_hole circle (at 0 0) (size 1.0 1.0) (drill 0.6) (layers "*.Cu")'
        f' (net {net[0]} "{net[1]}") (uuid "00000000-0000-4000-8000-{uid:012d}")))\n'
    )


NETS = [(1, "A"), (2, "B"), (3, "C"), (4, "D"), (5, "GND")]


def _board(tmp_path: Path, w: float = 10.0, h: float = 7.0, classes=(DEFAULT,)):
    """Four nets from a part on the front to a connector on the back that
    takes them in the opposite order, so they must cross and change layer;
    an existing via of A, which the router may use and must keep its own
    vias' holes clear of; and two through-hole GND pads, one in the way."""
    body = (
        f"(gr_rect (start 0 0) (end {w} {h}) (stroke (width 0.05) (type default))"
        ' (fill no) (layer "Edge.Cuts") (uuid "00000000-0000-4000-8000-000000000001"))\n'
    )
    body += (
        '(footprint "U" (layer "F.Cu") (at 2.5 3.5)\n'
        '  (property "Reference" "U1" (at 0 0) (layer "F.SilkS") (hide yes))\n'
    )
    for k, net in enumerate(NETS[:4]):
        body += _pad(str(k + 1), 0, -0.975 + 0.65 * k, net, "F.Cu", 10 + k)
    body += ")\n"
    body += (
        '(footprint "J" (layer "B.Cu") (at 7.5 3.5)\n'
        '  (property "Reference" "J1" (at 0 0) (layer "B.SilkS") (hide yes))\n'
    )
    for k, net in enumerate(reversed(NETS[:4])):
        body += _pad(str(k + 1), 0, -0.975 + 0.65 * k, net, "B.Cu", 20 + k)
    body += ")\n"
    body += _th("TP1", 5.0, 3.5, NETS[4], 30) + _th("TP2", 5.0, 6.0, NETS[4], 31)
    body += (
        '(via (at 5 1.0) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1)'
        ' (uuid "00000000-0000-4000-8000-000000000040"))\n'
    )
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
        '  (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
        '  (net 0 "")' + "".join(f' (net {i} "{n}")' for i, n in NETS) + "\n"
        + body + ")\n"
    )  # fmt: skip
    pro = {
        "board": {"design_settings": {"rules": RULES}},
        "net_settings": {"classes": list(classes)},
    }
    (tmp_path / "b.kicad_pro").write_text(json.dumps(pro))
    return pcb


def _with_plan(pcb: Path, plan) -> tuple[Copper, list]:
    """The board as kforge reads it with the plan's copper added, and each
    new item with the candidate it was made from."""
    copper = Copper(pcb)
    added = []
    for t in plan.tracks:
        cand = copper.candidate(t.start, t.end, t.width, t.layer, t.net)
        item = copper.track_item(cand)
        copper.replace(None, item)
        added.append((cand, item))
    for v in plan.vias:
        cand = copper.via_candidate(v.at, v.width, v.drill, v.net)
        item = copper.via_item(cand)
        copper.replace(None, item)
        added.append((cand, item))
    return copper, added


@pytest.fixture(scope="module")
def routed(tmp_path_factory):
    pcb = _board(tmp_path_factory.mktemp("grid"))
    return pcb, plan_grid_route(Copper(pcb), GridConfig())


def test_every_net_is_routed_and_joined(routed):
    pcb, plan = routed
    assert plan.unrouted == {}
    assert plan.routed == ["A", "B", "C", "D", "GND"]
    assert plan.vias, "the crossing needs layer changes"
    copper, _ = _with_plan(pcb, plan)
    found = clusters(copper, [n for _, n in NETS])
    assert {n: sum(c.in_ratsnest for c in cs) for n, cs in found.items()} == {
        n: 1 for _, n in NETS
    }


def test_every_new_track_and_via_keeps_every_rule_kforge_reads(routed):
    """Copper and hole clearance from the net classes and the board
    minimums, edge clearance, hole to hole and vias off SMD pads, as
    kforge.board.clearance answers for KiCad's DRC: the grid's rounding
    never undercuts one."""
    pcb, plan = routed
    copper, added = _with_plan(pcb, plan)
    broken = []
    for cand, item in added:
        if cand.kind == "via":
            why = copper.via_blocker(cand, skip=(item,))
            pad = copper.smd_pad_at_via(cand.at, cand.width, cand.drill)
            why = why or (pad.name if pad else None)
        else:
            why = copper.blocker(cand, skip=(item,))
        if why:
            broken.append((cand, why))
    assert broken == []


def test_same_net_vias_keep_hole_to_hole_spacing(routed):
    """A net's new vias are held to the hole-to-hole rule from each other
    and from its existing vias (a terminal via is a drilled hole too)."""
    _, plan = routed
    holes = [(5 * MM, 1 * MM, 200_000, "A")]  # the board's own via of A
    holes += [(v.at[0], v.at[1], v.drill, v.net) for v in plan.vias]
    for k, (x1, y1, d1, n1) in enumerate(holes):
        for x2, y2, d2, n2 in holes[k + 1 :]:
            if n1 == n2:
                web = math.hypot(x1 - x2, y1 - y2) - d1 / 2 - d2 / 2
                assert web >= 250_000, (n1, (x1, y1), (x2, y2))


def test_no_new_via_within_hole_to_hole_of_a_terminal_via_of_its_own_net(tmp_path):
    """The via of A at (5, 1) is A's terminal. No spot whose hole would
    come within 0.25 mm of its hole is offered to A for a new via."""
    pcb = _board(tmp_path)
    router = _Router(Copper(pcb), GridConfig(), ["A"])
    run = _NetRun(router, router.nets["A"], 0.0, False)
    g = router.grid
    offered = []
    for c in range(g.n):
        x, y = g.xy(c)
        centre = math.hypot(x - 5.0, y - 1.0)
        if centre < 0.2 + 0.25 and run.via_ok(c):
            offered.append((round(x, 3), round(y, 3), round(centre, 3)))
    assert offered == []


def test_a_free_cell_is_a_whole_cell_further_from_other_copper_than_the_rule(tmp_path):
    """Grid rounding: a track drawn straight between two free cells can
    pass up to 0.7 of a cell nearer an obstacle than either cell centre,
    so a cell is free to a net only if its centre is the clearance, the
    track's half width and one more cell from other nets' copper."""
    pcb = _board(tmp_path)
    router = _Router(Copper(pcb), GridConfig(), ["B"])
    net = router.nets["B"]
    plane = router.track_planes[("F.Cu", net.r_wide)]
    g = router.grid
    # U1's pad 1, net A: 0.8 x 0.4 mm about (2.5, 2.525).
    x0, x1, y0, y1 = 2.1, 2.9, 2.325, 2.725
    need = 0.15 + 0.075 + g.p
    near = []
    for c in range(g.n):
        x, y = g.xy(c)
        dx, dy = max(x0 - x, 0, x - x1), max(y0 - y, 0, y - y1)
        if math.hypot(dx, dy) < need - 1e-6 and plane.hard[c] in (0, net.nid):
            near.append((round(x, 3), round(y, 3)))
    assert near == []


def test_a_board_over_the_cell_budget_is_refused_with_its_size(tmp_path):
    pcb = _board(tmp_path, w=60.0, h=60.0)
    with pytest.raises(ForgeError) as e:
        plan_grid_route(Copper(pcb), GridConfig())
    said = str(e.value)
    assert "60.0 x 60.0 mm" in said
    assert f"{2401 * 2401:,} cells at 0.025 mm" in said
    assert f"budget of {MAX_CELLS:,} cells" in said
    assert "Freerouting" in said


def test_a_coarser_pitch_fits_a_bigger_board_in_the_budget(tmp_path):
    """The budget is in cells: at 0.05 mm a 60 mm board is under it."""
    pcb = _board(tmp_path, w=60.0, h=60.0)
    router = _Router(Copper(pcb), GridConfig(pitch_mm=0.05), [])
    assert router.grid.n <= MAX_CELLS


def test_settings_are_checked():
    assert grid_config(None) == GridConfig()
    got = grid_config(
        {
            "pitch_mm": 0.05, "layers": ["B.Cu"], "layer_cost": {"B.Cu": 1.5},
            "net_layers": {"SW": ["F.Cu"]}, "no_vias": ["RF"],
            "keep_clear": [{"ref": "Y1", "layers": ["F.Cu"], "allow": ["GND"]}],
            "via_in_pad": ["U5"], "passes": 120, "neck_mm": 0,
        }
    )  # fmt: skip
    assert got.pitch_mm == 0.05 and got.layer_cost == {"B.Cu": 1.5}
    assert got.net_layers == {"SW": ("F.Cu",)} and got.no_vias == ("RF",)
    assert got.keep_clear[0].allow == ("GND",) and got.passes == 120
    for bad in (
        {"pitch": 0.05},
        {"pitch_mm": 0},
        {"layers": "F.Cu"},
        {"passes": 0},
        {"keep_clear": [{"ref": "Y1"}]},
        {"neck_mm": -1},
    ):
        with pytest.raises(ForgeError, match=r"\[board.grid_route\]"):
            grid_config(bad)


def test_a_pitch_too_coarse_for_the_narrowest_track_is_refused(tmp_path):
    pcb = _board(tmp_path)
    with pytest.raises(ForgeError, match="half the narrowest track"):
        plan_grid_route(Copper(pcb), GridConfig(pitch_mm=0.1))


def test_a_net_held_to_a_layer_it_has_no_pad_on_is_refused(tmp_path):
    pcb = _board(tmp_path)
    with pytest.raises(ForgeError, match="on no layer it may route on"):
        plan_grid_route(
            Copper(pcb), GridConfig(net_layers={"A": ("F.Cu",)}, no_vias=("A",)), ["A"]
        )


def test_the_grid_engine_does_not_take_a_freerouting_jar(tmp_path, capsys):
    from kforge.cli import main

    pcb = _board(tmp_path)
    code = main(["board", "route", "--engine", "grid", "--pcb", str(pcb),
                 "--freerouting", "x.jar", "--repo", str(tmp_path)])  # fmt: skip
    assert code == 2
    assert "--freerouting goes with --engine freerouting" in capsys.readouterr().err


@pytest.mark.kicad
def test_route_grid_writes_a_board_kicad_s_drc_passes(tmp_path):
    """The last word on clearances is KiCad's: routed and written through
    the backend, the board has nothing unconnected and no violation, but
    perhaps the warning for A's own via when the router did not use it."""
    from kforge.board import route_grid
    from kforge.kicad import drc_json

    pcb = _board(tmp_path)
    report = route_grid(pcb, repo=tmp_path)
    assert report.still_open == [] and report.vias >= 2
    drc = drc_json(pcb)
    assert drc.get("unconnected_items", []) == []
    found = [
        (v["type"], [i["description"] for i in v["items"]])
        for v in drc.get("violations", [])
    ]
    dangling = [f for f in found if f[0] == "via_dangling"]
    assert [f for f in found if f[0] != "via_dangling"] == []
    assert dangling in ([], [("via_dangling", ["Via [A] on F.Cu - B.Cu"])])
