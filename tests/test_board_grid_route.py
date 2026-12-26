"""board route --engine grid (kforge.board.grid_router): a negotiated grid
router for small dense boards, checked on a small board written here and
held to kforge's own reading of KiCad's DRC (kforge.board.clearance), with
no KiCad."""

from __future__ import annotations

import json
import math
from itertools import pairwise
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board.clearance import Copper, Via
from kforge.board.connectivity import clusters
from kforge.board.grid_router import (
    MAX_CELLS,
    GridConfig,
    Microvias,
    RfNets,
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
E = (6, "E")  # on the board for a test's `extra` pads to take


def _board(
    tmp_path: Path,
    w: float = 10.0,
    h: float = 7.0,
    classes=(DEFAULT,),
    copper: int = 2,
    j_side: str = "B.Cu",
    extra: str = "",
    dielectrics: tuple[str, ...] = (),
):
    """Four nets from a part on the front to a connector on the back (or
    on j_side) that takes them in the opposite order, so they must cross
    and change layer; an existing via of A, which the router may use and
    must keep its own vias' holes clear of; and two through-hole GND pads,
    one in the way. `extra` is more of the board, as written."""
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
        f'(footprint "J" (layer "{j_side}") (at 7.5 3.5)\n'
        '  (property "Reference" "J1" (at 0 0) (layer "B.SilkS") (hide yes))\n'
    )
    for k, net in enumerate(reversed(NETS[:4])):
        body += _pad(str(k + 1), 0, -0.975 + 0.65 * k, net, j_side, 20 + k)
    body += ")\n" + extra
    body += _th("TP1", 5.0, 3.5, NETS[4], 30) + _th("TP2", 5.0, 6.0, NETS[4], 31)
    body += (
        '(via (at 5 1.0) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1)'
        ' (uuid "00000000-0000-4000-8000-000000000040"))\n'
    )
    pcb = tmp_path / "b.kicad_pcb"
    inner = "".join(f' ({2 + 2 * k} "In{k}.Cu" signal)' for k in range(1, copper - 1))
    setup = ""
    if dielectrics:  # the type of each dielectric, top down
        names = ["F.Cu", *(f"In{k}.Cu" for k in range(1, copper - 1)), "B.Cu"]
        plies = "".join(
            f'(layer "{lay}" (type "copper") (thickness 0.035))'
            + (f'(layer "dielectric {i + 1}" (type "{dielectrics[i]}")'
               " (thickness 0.2) (material \"FR4\") (epsilon_r 4.5))"
               if i < len(names) - 1 else "")
            for i, lay in enumerate(names)
        )  # fmt: skip
        setup = f"  (setup (stackup {plies}))\n"
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
        f'  (layers (0 "F.Cu" signal){inner} (2 "B.Cu" signal) (25 "Edge.Cuts" user))\n'
        + setup +
        '  (net 0 "")' + "".join(f' (net {i} "{n}")' for i, n in [*NETS, E]) + "\n"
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
        if v.layers:  # a microvia: copper on its own two layers only
            cand = Via(v.at, v.width, v.drill, v.net, v.layers, frozenset(v.layers),
                       cand.netclass, copper.courtyards)  # fmt: skip
        item = copper.via_item(cand)
        copper.replace(None, item)
        added.append((cand, item))
    return copper, added


@pytest.fixture(scope="module")
def routed(tmp_path_factory):
    pcb = _board(tmp_path_factory.mktemp("grid"))
    return pcb, plan_grid_route(Copper(pcb), GridConfig())


def _joined(pcb: Path, plan) -> dict[str, int]:
    """Each net's pieces with the plan's copper added: 1 where joined."""
    copper, _ = _with_plan(pcb, plan)
    found = clusters(copper, [n for _, n in NETS])
    return {n: sum(c.in_ratsnest for c in cs) for n, cs in found.items()}


def _broken(pcb: Path, plan) -> list:
    """The plan's new copper that breaks a rule kforge reads: copper and
    hole clearance from the net classes and the board minimums, edge
    clearance, hole to hole and vias off SMD pads, as
    kforge.board.clearance answers for KiCad's DRC."""
    copper, added = _with_plan(pcb, plan)
    broken = []
    for cand, item in added:
        if cand.kind == "via":
            why = copper.via_blocker(cand, skip=(item,))
            pad = copper.smd_pad_at_via(cand.at, cand.width, cand.drill)
            if pad and not (set(pad.layers) & set(cand.layers)):
                pad = None  # a microvia does not reach a pad on another layer
            why = why or (pad.name if pad else None)
        else:
            why = copper.blocker(cand, skip=(item,))
        if why:
            broken.append((cand, why))
    return broken


def _same_net_webs(plan, terminal=(5 * MM, 1 * MM, 200_000, "A")) -> list:
    """(net, web) between each two holes of one net: the plan's vias and
    the board's own via of A."""
    holes = [terminal] + [(v.at[0], v.at[1], v.drill, v.net) for v in plan.vias]
    return [
        (n1, math.hypot(x1 - x2, y1 - y2) - d1 / 2 - d2 / 2)
        for k, (x1, y1, d1, n1) in enumerate(holes)
        for x2, y2, d2, n2 in holes[k + 1 :]
        if n1 == n2
    ]


def test_every_net_is_routed_and_joined(routed):
    pcb, plan = routed
    assert plan.unrouted == {}
    assert plan.routed == ["A", "B", "C", "D", "GND"]
    assert plan.vias, "the crossing needs layer changes"
    assert _joined(pcb, plan) == {n: 1 for _, n in NETS}


def test_every_new_track_and_via_keeps_every_rule_kforge_reads(routed):
    """The grid's rounding never undercuts a rule."""
    pcb, plan = routed
    assert _broken(pcb, plan) == []


def test_same_net_vias_keep_hole_to_hole_spacing(routed):
    """A net's new vias are held to the hole-to-hole rule from each other
    and from its existing vias (a terminal via is a drilled hole too)."""
    _, plan = routed
    assert [(n, web) for n, web in _same_net_webs(plan) if web < 250_000] == []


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


def test_the_new_settings_are_checked():
    got = grid_config(
        {
            "microvias": {"layers": [["B.Cu", "In2.Cu"]], "width_mm": 0.3,
                          "drill_mm": 0.1, "cost": 8},
            "rf": {"nets": ["RF_50"], "guard_mm": 0.4, "guard_net": "GND"},
            "only_nets_with_pads_on": ["F.Cu"],
        }
    )  # fmt: skip
    assert got.microvias == Microvias((("B.Cu", "In2.Cu"),), 0.3, 0.1, 8.0)
    assert got.rf == RfNets(("RF_50",), 0.4, "GND")
    assert got.only_nets_with_pads_on == ("F.Cu",)
    off = grid_config({})
    assert (off.microvias, off.rf, off.only_nets_with_pads_on) == (None, None, ())
    assert grid_config({"microvias": {"layers": [["F.Cu", "In1.Cu"]]}}).microvias == (
        Microvias((("F.Cu", "In1.Cu"),))
    )
    for bad in (
        {"microvias": {"layers": ["B.Cu", "In2.Cu"]}},
        {"microvias": {"layers": [["B.Cu", "B.Cu"]]}},
        {"microvias": {"layers": []}},
        {
            "microvias": {
                "layers": [["B.Cu", "In2.Cu"]],
                "drill_mm": 0.3,
                "width_mm": 0.3,
            }
        },
        {"microvias": {"layers": [["B.Cu", "In2.Cu"]], "size": 0.3}},
        {"rf": {"guard_mm": 0.4}},
        {"rf": {"nets": []}},
        {"rf": {"nets": ["RF"], "guard_mm": -1}},
        {"only_nets_with_pads_on": "F.Cu"},
    ):
        with pytest.raises(ForgeError, match=r"\[board.grid_route\]"):
            grid_config(bad)


# --- laser microvias


def _micro_board(tmp_path: Path, **kw) -> Path:
    """Both parts on the front of a 4-layer board, so the crossing nets
    change to In1.Cu and back. Prepreg against each outer foil, as a
    laser microvia needs, and core in the middle."""
    kw.setdefault("dielectrics", ("prepreg", "core", "prepreg"))
    return _board(tmp_path, copper=4, j_side="F.Cu", **kw)


@pytest.mark.parametrize(
    "dielectrics, says",
    [
        (("core", "prepreg", "core"), "core"),
        ((), "stackup"),
    ],
)
def test_a_microvia_pair_must_cross_prepreg_only(tmp_path, dielectrics, says):
    """A laser drills prepreg, not core: KiCad 11's DRC calls a microvia
    across core microvia_crosses_core. A board with no stackup leaves the
    dielectric unknown, and KiCad then takes it as core, so that refuses
    too."""
    pcb = _micro_board(tmp_path, dielectrics=dielectrics)
    with pytest.raises(ForgeError, match=says):
        plan_grid_route(Copper(pcb), MICRO)


MICRO = GridConfig(
    layers=("F.Cu", "In1.Cu"),
    microvias=Microvias((("F.Cu", "In1.Cu"),), cost=5.0),
)


def test_a_layer_change_between_a_microvia_pair_is_a_microvia(tmp_path):
    """Cheaper than a through via, every layer change between F.Cu and
    In1.Cu is a microvia of the net class's size (KiCad's own 0.3/0.1 mm
    here), and the board keeps every rule with them."""
    pcb = _micro_board(tmp_path)
    plan = plan_grid_route(Copper(pcb), MICRO)
    assert plan.unrouted == {}
    assert plan.vias, "the crossing needs layer changes"
    assert {(v.layers, v.width, v.drill) for v in plan.vias} == {
        (("F.Cu", "In1.Cu"), 300_000, 100_000)
    }
    assert _joined(pcb, plan) == {n: 1 for _, n in NETS}
    assert _broken(pcb, plan) == []
    assert [(n, web) for n, web in _same_net_webs(plan) if web < 250_000] == []


def test_a_microvia_takes_the_size_the_table_or_the_net_class_gives(tmp_path):
    cls = {**DEFAULT, "microvia_diameter": 0.35, "microvia_drill": 0.12}
    pcb = _micro_board(tmp_path, classes=(cls,))
    plan = plan_grid_route(Copper(pcb), MICRO)
    assert {(v.width, v.drill) for v in plan.vias} == {(350_000, 120_000)}
    table = GridConfig(
        layers=MICRO.layers,
        microvias=Microvias((("F.Cu", "In1.Cu"),), 0.32, 0.11, cost=5.0),
    )
    plan = plan_grid_route(Copper(pcb), table)
    assert {(v.width, v.drill) for v in plan.vias} == {(320_000, 110_000)}


def test_without_microvias_every_layer_change_is_a_through_via(tmp_path):
    pcb = _micro_board(tmp_path)
    plan = plan_grid_route(Copper(pcb), GridConfig(layers=MICRO.layers))
    assert plan.vias and {v.layers for v in plan.vias} == {()}


def test_a_microvia_pair_must_be_neighbours_the_router_routes_on(tmp_path):
    pcb = _micro_board(tmp_path)
    with pytest.raises(ForgeError, match="next to each other"):
        _Router(
            Copper(pcb),
            GridConfig(microvias=Microvias((("F.Cu", "In2.Cu"),))),
            None,
        )
    with pytest.raises(ForgeError, match="does not route on"):
        _Router(
            Copper(pcb),
            GridConfig(layers=("F.Cu", "B.Cu"), microvias=MICRO.microvias),
            None,
        )


def test_a_microvia_keeps_off_smd_pads_on_its_own_layers_only(tmp_path):
    """A pad on B.Cu is no reason to keep an F.Cu to In1.Cu microvia away;
    U1's pads on F.Cu are."""
    pcb = _micro_board(tmp_path)
    router = _Router(Copper(pcb), MICRO, None)
    g = router.grid
    no_micro = router.no_micro[("F.Cu", "In1.Cu")]
    assert no_micro[g.cell(2.5, 2.525)]  # U1 pad 1, F.Cu
    assert router.no_via[g.cell(2.5, 2.525)]
    (tmp_path / "back").mkdir()
    pcb = _board(
        tmp_path / "back", copper=4, dielectrics=("prepreg", "core", "prepreg")
    )  # J1 on B.Cu
    router = _Router(Copper(pcb), GridConfig(microvias=MICRO.microvias), None)
    g = router.grid
    assert router.no_via[g.cell(7.5, 2.525)]  # J1 pad 1, B.Cu
    assert not router.no_micro[("F.Cu", "In1.Cu")][g.cell(7.5, 2.525)]


# --- rf nets first, then frozen


def test_an_rf_net_is_routed_first_on_a_board_with_nothing_routed(tmp_path):
    """Routed first, A takes the path it would take alone, and keeps it:
    the others route round it."""
    pcb = _board(tmp_path)
    alone = plan_grid_route(Copper(pcb), GridConfig(), ["A"])
    plan = plan_grid_route(Copper(pcb), GridConfig(rf=RfNets(("A",))))
    assert plan.unrouted == {}
    assert plan.log[0] == "rf: routed A first, now fixed"
    assert [t for t in plan.tracks if t.net == "A"] == alone.tracks
    assert [v for v in plan.vias if v.net == "A"] == alone.vias
    assert _joined(pcb, plan) == {n: 1 for _, n in NETS}
    assert _broken(pcb, plan) == []


def test_a_frozen_net_is_hard_copper_to_every_other(tmp_path):
    pcb = _board(tmp_path)
    router = _Router(Copper(pcb), GridConfig(rf=RfNets(("A",))), None)
    routes, failed = router.route_rf()
    assert failed == {} and list(routes) == ["A"]
    a, b = router.nets["A"], router.nets["B"]
    g = router.grid
    plane = router.track_planes[("F.Cu", b.r_wide)]
    _, _, pts = next(t for t in routes["A"].tracks if t[0] == "F.Cu")
    x, y = pts[0] if pts[0] != pts[-1] else pts[1]
    assert plane.hard[g.cell(x, y)] not in (0, b.nid)  # B may not go there
    assert plane.hard[g.cell(x, y)] in (a.nid, 0xFFFF)
    router.unblock(a)  # nothing rips a frozen net up
    assert plane.hard[g.cell(x, y)] not in (0, b.nid)


def _distance(p, a, b) -> float:
    """From point p to segment ab."""
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    t = (
        0.0
        if dx == dy == 0
        else ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    )
    t = min(max(t, 0.0), 1.0)
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def _seg_gap(s, t) -> float:
    """Between two segments that do not cross: the least end-to-segment."""
    return min(
        _distance(s.start, t.start, t.end), _distance(s.end, t.start, t.end),
        _distance(t.start, s.start, s.end), _distance(t.end, s.start, s.end),
    )  # fmt: skip


def test_an_rf_net_s_guard_band_keeps_other_nets_off_the_layer_next_to_it(tmp_path):
    """A on F.Cu, held there, with a 0.5 mm guard band on In1.Cu: no other
    net's track on In1.Cu comes into it, but GND, the guard's net, may."""
    pcb = _board(tmp_path, copper=4, j_side="F.Cu")
    config = GridConfig(
        net_layers={"A": ("F.Cu",)},
        rf=RfNets(("A",), guard_mm=0.5, guard_net="GND"),
    )
    router = _Router(Copper(pcb), config, None)
    g = router.grid
    plane = router.track_planes[("In1.Cu", router.nets["B"].r_wide)]
    before = plane.hard[:]
    routes, _ = router.route_rf()
    band = []  # In1.Cu cells free to B before, within 0.5 mm of A's edge
    for layer, width_nm, pts in routes["A"].tracks:
        assert layer == "F.Cu"
        for (ax, ay), (bx, by) in pairwise(pts):
            for c in range(g.n):
                x, y = g.xy(c)
                near = _distance((x, y), (ax, ay), (bx, by)) - width_nm / 2e6
                if near < 0.5 and before[c] == 0:
                    band.append(c)
    assert band
    gnd, b = router.nets["GND"].nid, router.nets["B"].nid
    assert {plane.hard[c] for c in band} == {gnd}  # GND only: not B
    assert b != gnd
    plan = plan_grid_route(Copper(pcb), config)
    assert plan.unrouted == {}
    feed = [t for t in plan.tracks if t.net == "A"]
    for t in plan.tracks:
        if t.layer == "In1.Cu" and t.net not in ("A", "GND"):
            for f in feed:
                gap = _seg_gap(t, f) - t.width / 2 - f.width / 2
                assert gap >= 500_000, (t, f)


def test_an_rf_net_must_be_on_the_board(tmp_path):
    pcb = _board(tmp_path)
    with pytest.raises(ForgeError, match="rf names RF, a net not on the board"):
        _Router(Copper(pcb), GridConfig(rf=RfNets(("RF",))), None)


# --- layers kept for nets with a pad there


def _e_pads(side: str = "B.Cu") -> str:
    """Net E: two pads on `side` only, 6 mm apart along the board's foot."""
    return (
        f'(footprint "E" (layer "{side}") (at 2 6.3)\n'
        '  (property "Reference" "J2" (at 0 0) (layer "B.SilkS") (hide yes))\n'
        + _pad("1", 0, 0, E, side, 50) + _pad("2", 6, 0, E, side, 51) + ")\n"
    )  # fmt: skip


def test_a_layer_only_nets_with_a_pad_on_it_may_use(tmp_path):
    """With B.Cu dear, E's pads on B.Cu would rather run on F.Cu; held to
    nets with a pad on F.Cu, E stays on B.Cu, while A to D, which have
    pads on F.Cu, and GND, whose through-hole pads have copper there, may
    use F.Cu."""
    pcb = _board(tmp_path, h=8.0, extra=_e_pads())
    dear = {"B.Cu": 6.0}
    free = plan_grid_route(Copper(pcb), GridConfig(layer_cost=dear), ["E"])
    assert {t.layer for t in free.tracks} & {"F.Cu"}, "E would use F.Cu"
    config = GridConfig(layer_cost=dear, only_nets_with_pads_on=("F.Cu",))
    router = _Router(Copper(pcb), config, None)
    assert {n: [router.layers[k] for k in net.layers] for n, net in router.nets.items()} == {
        "A": ["F.Cu", "B.Cu"], "B": ["F.Cu", "B.Cu"], "C": ["F.Cu", "B.Cu"],
        "D": ["F.Cu", "B.Cu"], "GND": ["F.Cu", "B.Cu"], "E": ["B.Cu"],
    }  # fmt: skip
    assert not router.nets["E"].vias
    plan = plan_grid_route(Copper(pcb), config, ["E"])
    assert plan.routed == ["E"]
    assert plan.tracks and {t.layer for t in plan.tracks} == {"B.Cu"}


def test_it_holds_any_layer_named_not_only_the_front(tmp_path):
    pcb = _board(tmp_path, h=8.0, extra=_e_pads("F.Cu"))
    router = _Router(Copper(pcb), GridConfig(only_nets_with_pads_on=("B.Cu",)), None)
    assert [router.layers[k] for k in router.nets["E"].layers] == ["F.Cu"]
    assert [router.layers[k] for k in router.nets["A"].layers] == ["F.Cu", "B.Cu"]


def test_a_net_held_to_a_layer_after_the_first_routes_on_it(tmp_path):
    """A net's terminals are numbered by its own layers, as its search
    reads them: held to B.Cu alone, E's pads are on its first layer."""
    pcb = _board(tmp_path, h=8.0, extra=_e_pads())
    plan = plan_grid_route(Copper(pcb), GridConfig(net_layers={"E": ("B.Cu",)}), ["E"])
    assert plan.routed == ["E"]
    assert plan.tracks and {t.layer for t in plan.tracks} == {"B.Cu"}


def test_a_layer_named_for_pads_must_be_on_the_board(tmp_path):
    pcb = _board(tmp_path)
    with pytest.raises(ForgeError, match="only_nets_with_pads_on names In1.Cu"):
        _Router(Copper(pcb), GridConfig(only_nets_with_pads_on=("In1.Cu",)), None)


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


@pytest.mark.kicad
def test_route_grid_writes_microvias_kicad_s_drc_passes(tmp_path):
    """Laser microvias written through the backend: KiCad reads them as
    microvias between F.Cu and In1.Cu, and its DRC finds nothing."""
    from kforge.board import route_grid
    from kforge.kicad import drc_json
    from kforge.sexpr import parse_file

    pcb = _micro_board(tmp_path)
    (tmp_path / "kforge.toml").write_text(
        "[board.grid_route]\n"
        'layers = ["F.Cu", "In1.Cu"]\n'
        'microvias = { layers = [["F.Cu", "In1.Cu"]], cost = 5 }\n'
    )
    report = route_grid(pcb, repo=tmp_path)
    assert report.still_open == []
    vias = [v for v in parse_file(pcb).all("via") if "micro" in v.atoms()]
    assert vias, "no microvia written"
    assert {tuple(v.need("layers").atoms()) for v in vias} == {("F.Cu", "In1.Cu")}
    drc = drc_json(pcb)
    assert drc.get("unconnected_items", []) == []
    found = [
        (v["type"], [i["description"] for i in v["items"]])
        for v in drc.get("violations", [])
    ]
    assert [f for f in found if f[0] != "via_dangling"] == []


def _qfn(heatsink: bool = True) -> str:
    """U9: four pins round an exposed pad, all GND, in the board's empty
    top-left corner; KiCad's libraries mark the exposed pad a heatsink."""
    gnd = NETS[4]
    prop = " (property pad_prop_heatsink)" if heatsink else ""
    pins = "".join(
        _pad(str(k + 1), x, y, gnd, "F.Cu", 50 + k)
        for k, (x, y) in enumerate([(-1.2, 0), (1.2, 0), (0, -1.2), (0, 1.2)])
    )
    return (
        '(footprint "QFN" (layer "F.Cu") (at 2.0 1.6)\n'
        '  (property "Reference" "U9" (at 0 0) (layer "F.SilkS") (hide yes))\n'
        + pins
        + f'  (pad "5" smd rect (at 0 0) (size 1.2 1.2) (layers "F.Cu"){prop}'
        f' (net {gnd[0]} "{gnd[1]}") (uuid "00000000-0000-4000-8000-000000000060"))\n'
        ")\n"
    )


def test_via_in_pad_on_a_part_means_its_exposed_pads(tmp_path):
    """ICARUS main, 2026-12-26: via_in_pad = ["U4"] let the router drop a
    via into an ordinary pin of U4 and lay via rings on three more, each
    a PCB-VIAPAD finding. A part's name means its exposed pads (marked a
    heatsink, or large and central); a single pad is named as "U9:2"."""
    for heatsink in (True, False):
        d = tmp_path / str(heatsink)
        d.mkdir()
        pcb = _board(d, extra=_qfn(heatsink))
        router = _Router(Copper(pcb), GridConfig(via_in_pad=("U9",)), [])
        assert router.via_pads == {"U9:5"}
    router = _Router(Copper(pcb), GridConfig(via_in_pad=("U9:2",)), [])
    assert router.via_pads == {"U9:2"}
    for bad, why in (("U1", "no exposed pad"), ("U9:7", "not on the board")):
        with pytest.raises(ForgeError, match=why):
            _Router(Copper(pcb), GridConfig(via_in_pad=(bad,)), [])
