"""kforge.board.copper: a board's copper merged as KiCad's connection-width
and copper-sliver DRC merge it, read from the file with no KiCad, so the
PCB-DRC gate can say where a neck or a sliver is on KiCad 11."""

from __future__ import annotations

import json
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board import board_necks, board_slivers
from kforge.board.copper import (
    ARC_HIGH_DEF,
    ARC_LOW_DEF,
    _Board,
    _moved,
    _rot,
    _union,
    layer_copper,
    net_copper,
)

FIXTURES = Path(__file__).parent / "fixtures" / "board"
MM = 1_000_000


@pytest.fixture(autouse=True)
def _no_pcbnew(monkeypatch):
    """The readers are what KiCad 11 runs; test them on any machine."""
    monkeypatch.setattr("kforge.board._has_pcbnew", lambda: False)


def _items(board: _Board, error: int, outside: bool) -> dict:
    """Every item's polygons by (uuid, layer), as copper.py draws them."""
    out = {}

    def uuid(node):
        return node.need("uuid").atom()

    for t in board.tracks():
        if t.head == "via":
            for layer in board.order:
                if board.via_on(t, layer):
                    out[uuid(t), layer] = [[board.via_ring(t, error, outside)]]
        else:
            out[uuid(t), t.need("layer").atom()] = [
                [board.track_ring(t, error, outside)]
            ]
    for fp in board.footprints:
        for pad in fp.pads:
            for layer in board.order:
                out[uuid(pad.node), layer] = board.pad_polys(fp, pad, error, outside)

        def move(p, fp=fp):
            return _moved(_rot(p, fp.rot), fp.pos)

        for node in fp.node.all("fp_poly") + fp.node.all("fp_line"):
            layer = node.need("layer").atom()
            out[uuid(node), layer] = board.drawing(node, move, error, outside, fp.owner)
    for node in board.root.all("gr_circle") + board.root.all("gr_poly"):
        layer = node.need("layer").atom()
        out[uuid(node), layer] = board.drawing(node, lambda p: p, error, outside, "")
    return out


@pytest.mark.parametrize(("mode", "error", "outside"), [
    ("outside", ARC_HIGH_DEF, True),   # the connection-width check
    ("inside", ARC_LOW_DEF, False),    # the copper-sliver check
])  # fmt: skip
def test_each_item_is_the_polygon_kicad_makes_of_it(mode, error, outside):
    """Pads of every shape at odd angles, on a footprint turned 30 degrees
    and on one flipped to the back, a track, an arc track, vias and drawn
    copper: each the same points pcbnew's TransformShapeToPolygon gives
    (tests/fixtures/board/copper-items.json, from KiCad 10.0.9's pcbnew)."""
    want = json.loads((FIXTURES / "copper-items.json").read_text())["modes"][mode]
    assert want["error"] == error
    mine = _items(_Board(FIXTURES / "copper.kicad_pcb"), error, outside)
    assert len(want["items"]) == 32
    for item in want["items"]:
        key = (item["uuid"], item["layer"])
        # The same corners; a corner repeated in place, which the merge
        # drops, may be there in one and not the other.
        kicad = [
            sorted(set(map(tuple, ring))) for poly in item["polys"] for ring in poly
        ]
        got = [sorted(set(ring)) for poly in mine[key] for ring in poly]
        assert got == kicad, key


def _board(tmp_path: Path, body: str, layers: str = "") -> Path:
    pcb = tmp_path / "c.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20260206) (generator "pcbnew")\n'
        '  (layers (0 "F.Cu" signal)' + layers + ' (2 "B.Cu" signal))\n'
        '  (net 0 "") (net 1 "GND")\n' + body + ")\n"
    )
    return pcb


def _fill(points_nm, layer="F.Cu", net='(net 1) (net_name "GND")') -> str:
    pts = " ".join(f"(xy {x / MM} {y / MM})" for x, y in points_nm)
    return (
        f'(zone {net} (layer "{layer}") (hatch edge 0.5)\n'
        f"  (polygon (pts {pts}))\n"
        f'  (filled_polygon (layer "{layer}") (pts {pts})))\n'
    )


def _dumbbell(bridge_mm: float) -> list[tuple[int, int]]:
    """Two 2 mm squares joined by a 1 mm-long bridge, at (10, 10) mm."""
    h = round(bridge_mm * MM / 2)
    pts = [
        (0, 0), (2 * MM, 0), (2 * MM, MM - h), (3 * MM, MM - h), (3 * MM, 0),
        (5 * MM, 0), (5 * MM, 2 * MM), (3 * MM, 2 * MM), (3 * MM, MM + h),
        (2 * MM, MM + h), (2 * MM, 2 * MM), (0, 2 * MM),
    ]  # fmt: skip
    return [(x + 10 * MM, y + 10 * MM) for x, y in pts]


def test_a_neck_in_a_zone_fill_is_found_from_the_file(tmp_path):
    """As tests/test_necks.py finds it through pcbnew."""
    pcb = _board(tmp_path, _fill(_dumbbell(0.05)))
    (neck,) = board_necks(pcb, [("GND", "F.Cu", 0.1)])[("GND", "F.Cu")]
    assert neck.width == pytest.approx(0.05 * MM, abs=1000)
    assert neck.at[1] == pytest.approx(11 * MM, abs=1000)
    assert board_necks(pcb, [("GND", "F.Cu", 0.04)])[("GND", "F.Cu")] == []


def test_a_track_over_the_bridge_widens_the_neck_away(tmp_path):
    """Tracks merge with the fill they cross, as KiCad's check merges them."""
    track = '(segment (start 11 11) (end 14 11) (width 0.3) (layer "F.Cu") (net 1))\n'
    pcb = _board(tmp_path, _fill(_dumbbell(0.05)) + track)
    assert board_necks(pcb, [("GND", "F.Cu", 0.1)])[("GND", "F.Cu")] == []


def test_a_footprint_s_own_zone_is_copper_of_its_net(tmp_path):
    """KiCad's check takes footprint zones with the board's own
    (m_DRCCopperZones); one that closes the bridge leaves no neck."""
    patch = [
        (12 * MM, 10 * MM),
        (13 * MM, 10 * MM),
        (13 * MM, 12 * MM),
        (12 * MM, 12 * MM),
    ]
    fp = (
        '(footprint "T:Z" (layer "F.Cu") (at 0 0)\n'
        '  (property "Reference" "Z1")\n' + _fill(patch) + ")\n"
    )
    pcb = _board(tmp_path, _fill(_dumbbell(0.05)) + fp)
    assert board_necks(pcb, [("GND", "F.Cu", 0.1)])[("GND", "F.Cu")] == []


def test_an_inner_layer_answers_to_the_name_the_board_gives_it(tmp_path):
    """KiCad's report names an inner layer by its board name ("GND")."""
    pcb = _board(
        tmp_path, _fill(_dumbbell(0.05), layer="In1.Cu"), ' (4 "In1.Cu" power "GND")'
    )
    by_name = net_copper(pcb, [("GND", "GND")])["sets"][0]
    by_id = net_copper(pcb, [("GND", "In1.Cu")])["sets"][0]
    assert by_name["layer"] == "GND"
    assert by_name["chains"] == by_id["chains"] and by_id["chains"]


def _spike(base_mm: float) -> list[tuple[int, int]]:
    """A 4 x 2 mm block with an 11-degree spike, at (10, 10) mm."""
    h = round(base_mm * MM / 2)
    pts = [
        (0, 0), (4 * MM, 0), (4 * MM, 2 * MM), (2 * MM + h, 2 * MM),
        (2 * MM, 4 * MM), (2 * MM - h, 2 * MM), (0, 2 * MM),
    ]  # fmt: skip
    return [(x + 10 * MM, y + 10 * MM) for x, y in pts]


def test_a_sliver_in_a_zone_fill_is_found_from_the_file(tmp_path):
    """As tests/test_slivers.py finds it through pcbnew."""
    pcb = _board(tmp_path, _fill(_spike(0.4)))
    assert board_slivers(pcb, ["F.Cu"]) == {"F.Cu": [(12.0, 14.0)]}


def test_only_outer_outlines_are_kept_for_the_sliver_check(tmp_path):
    ring = _fill([(0, 0), (6 * MM, 0), (6 * MM, 6 * MM), (0, 6 * MM)])
    hole = '(gr_rect (start 2 2) (end 4 4) (stroke (width 0.1)) (fill no) (layer "F.Cu"))\n'
    (outline,) = layer_copper(_board(tmp_path, ring + hole), ["F.Cu"])["F.Cu"]
    xs = sorted({x for x, _ in outline})
    assert xs[0] == 0 and xs[-1] == 6 * MM


# --- what kforge does not model refuses, naming it -------------------------


def _refusal(pcb: Path, layer_check: bool) -> str:
    with pytest.raises(ForgeError) as e:
        if layer_check:
            layer_copper(pcb, ["F.Cu"])
        else:
            net_copper(pcb, [("GND", "In1.Cu")])
    return str(e.value)


def test_a_via_that_drops_unconnected_layers_refuses(tmp_path):
    """Whether it has copper on In1.Cu depends on connectivity."""
    via = (
        '(via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") '
        "(remove_unused_layers yes) (net 1))\n"
    )
    pcb = _board(tmp_path, via, ' (4 "In1.Cu" signal)')
    assert "the via at (5, 5)" in _refusal(pcb, layer_check=False)


def test_a_pad_that_drops_unconnected_layers_refuses(tmp_path):
    fp = (
        '(footprint "T:P" (layer "F.Cu") (at 5 5)\n'
        '  (property "Reference" "J1")\n'
        '  (pad "1" thru_hole circle (at 0 0) (size 1.6 1.6) (drill 0.9) '
        '(layers "*.Cu") (remove_unused_layers yes) (net 1 "GND")))\n'
    )
    pcb = _board(tmp_path, fp, ' (4 "In1.Cu" signal)')
    assert "J1" in _refusal(pcb, layer_check=False)


def test_a_via_with_a_size_for_each_layer_refuses(tmp_path):
    via = (
        '(via (at 5 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") '
        '(padstack (mode front_inner_back) (layer "Inner" (size 0.5))) (net 1))\n'
    )
    pcb = _board(tmp_path, via, ' (4 "In1.Cu" signal)')
    assert "front_inner_back" in _refusal(pcb, layer_check=False)


@pytest.mark.parametrize("drawing", [
    '(gr_text "HI" (at 5 5) (layer "F.Cu") (effects (font (size 1 1))))',
    '(gr_arc (start 1 1) (mid 2 0.5) (end 3 1) (stroke (width 0.2)) (layer "F.Cu"))',
    '(gr_line (start 1 1) (end 3 1) (stroke (width 0.2)) (layer "F.Cu") (end_shape arrow))',
    '(gr_line (start 1 1) (end 3 1) (stroke (width 0)) (layer "F.Cu"))',
])  # fmt: skip
def test_copper_kforge_does_not_draw_as_kicad_does_refuses(tmp_path, drawing):
    pcb = _board(tmp_path, drawing + "\n")
    assert "copper" in _refusal(pcb, layer_check=True)


def test_a_field_on_copper_refuses(tmp_path):
    """KiCad draws a footprint's fields on copper into the sliver check,
    hidden or not; kforge draws no text."""
    fp = (
        '(footprint "T:F" (layer "F.Cu") (at 5 5)\n'
        '  (property "Reference" "U9" (at 0 0) (layer "F.Cu")))\n'
    )
    assert "U9" in _refusal(_board(tmp_path, fp), layer_check=True)


def test_a_footprints_zone_fill_reads_the_same_from_kicad_10_and_11():
    """KiCad 11 writes a footprint's zone outline in the footprint's frame
    but its fill, as before, on the board: the copper read is the same
    from a board pcbnew 10 saved and from it upgraded by KiCad 11's
    kicad-cli (kicad11/mkzones.py). KiCad 11 writes the zones in another
    order."""
    kicad11 = Path(__file__).parent / "fixtures" / "kicad11"
    fills = []
    for name in ("zones-10", "zones-11"):
        board = _Board(kicad11 / f"{name}.kicad_pcb")
        fills.append(
            sorted(
                (layer, board.fill(zone, layer, ""))
                for zone, _ in board.zones()
                for layer in ("F.Cu", "B.Cu")
            )
        )
    assert sum(len(f) for _, f in fills[0]) == 2
    assert fills[0] == fills[1]


# Squares, diamonds and triangles with many local minima at the same height.
_TIED_MINIMA = [
    [(190, 0), (220, 0), (220, 30), (190, 30)],
    [(120, 10), (180, 10), (150, 40)],
    [(50, 20), (70, 40), (50, 60), (30, 40)],
    [(290, 20), (300, 30), (290, 40), (280, 30)],
    [(240, 0), (260, 20), (240, 40), (220, 20)],
    [(250, 10), (290, 10), (270, 30)],
    [(180, 10), (190, 20), (180, 30), (170, 20)],
    [(180, 10), (200, 10), (200, 30), (180, 30)],
    [(180, 0), (220, 0), (200, 20)],
    [(10, 0), (40, 30), (10, 60), (-20, 30)],
    [(160, 20), (180, 40), (160, 60), (140, 40)],
    [(290, 20), (330, 20), (310, 40)],
    [(190, 0), (200, 10), (190, 20), (180, 10)],
    [(40, 10), (60, 10), (60, 30), (40, 30)],
    [(30, 20), (50, 40), (30, 60), (10, 40)],
    [(110, 0), (170, 0), (140, 30)],
    [(60, 0), (90, 30), (60, 60), (30, 30)],
]


@pytest.mark.xfail(
    sys.platform == "linux"
    and tuple(map(int, version("pyclipper").split(".")[:2])) <= (1, 4),
    reason="pyclipper 1.4 sorts its local minima with std::sort, and libstdc++ "
    "orders tied ones so that this merge drops (200, 30)",
    strict=True,
)
def test_a_merge_keeps_the_same_points_on_every_platform():
    """Clipper 1 sorts local minima by height alone with std::sort, so the
    order of minima at one height, and with it which points in line with
    their neighbours survive the merge, depends on the C++ library pyclipper
    was built with: here macOS keeps (200, 30) and Linux drops it. Clipper2,
    which KiCad uses, sorts them with std::stable_sort, and pyclipper built
    so keeps it on both."""
    merged = _union([[ring] for ring in _TIED_MINIMA])
    assert any((200, 30) in ring for poly in merged for ring in poly)
