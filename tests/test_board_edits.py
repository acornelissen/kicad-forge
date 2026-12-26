"""kforge.board.edits: the board's routing read for an edit, and edits
carried out by the backend."""

import pytest

from kforge import ForgeError
from kforge.board.edits import Lock, Remove, routed_items, to_json

BOARD = """(kicad_pcb (version 20260206) (generator "pcbnew")
\t(segment (start 0 0) (end 1 0) (width 0.2) (layer "F.Cu") (net "GND")
\t\t(uuid "aaaa"))
\t(arc (start 0 0) (mid 1 1) (end 2 0) (width 0.2) (layer "F.Cu") (net "VCC")
\t\t(locked yes) (uuid "bbbb"))
\t(via (at 1 1) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (uuid "cccc"))
\t(via locked (at 2 2) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND")
\t\t(uuid "dddd"))
)
"""


def test_routing_is_read_with_its_uuid_net_and_lock(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(BOARD)
    got = [(i.uuid, i.kind, i.net, i.locked) for i in routed_items(pcb)]
    assert got == [
        ("aaaa", "segment", "GND", False),
        ("bbbb", "arc", "VCC", True),
        ("cccc", "via", "", False),
        ("dddd", "via", "GND", True),
    ]


def test_an_edit_travels_as_json():
    assert to_json([Remove(("a", "b"))]) == [{"op": "remove", "uuids": ["a", "b"]}]
    assert to_json([Lock(("a",)), Lock(("b",), locked=False)]) == [
        {"op": "lock", "uuids": ["a"], "locked": True},
        {"op": "lock", "uuids": ["b"], "locked": False},
    ]


@pytest.mark.kicad
def test_an_edit_naming_an_item_not_there_changes_nothing(tmp_path):
    from kforge.board import _run

    src = __import__("pathlib").Path(__file__).parent.parent / "examples/qwiic-power"
    pcb = tmp_path / "qwiic-power.kicad_pcb"
    pcb.write_bytes((src / "qwiic-power.kicad_pcb").read_bytes())
    before = pcb.read_bytes()
    first = routed_items(pcb)[0].uuid
    edits = to_json([Remove((first, "00000000-0000-0000-0000-000000000000"))])
    with pytest.raises(ForgeError, match="no track, via or zone"):
        _run({"pcb": str(pcb), "edits": edits}, "apply")
    assert pcb.read_bytes() == before


@pytest.mark.kicad
def test_apply_locks_and_unlocks_and_removes_a_zone(tmp_path):
    """board route holds other nets' copper by locking it, lets it go
    again, and takes rule areas and pours out of the router's copy."""
    from kforge.board import _run
    from kforge.model.from_pcb import load_pcb

    src = __import__("pathlib").Path(__file__).parent.parent / "examples/qwiic-power"
    pcb = tmp_path / "qwiic-power.kicad_pcb"
    pcb.write_bytes((src / "qwiic-power.kicad_pcb").read_bytes())
    text = pcb.read_text()
    # A rule area to remove, written as KiCad writes one.
    pcb.write_text(text.rstrip()[:-1] + (
        '\t(zone (net "") (layers "F.Cu") (uuid "0f0f0f0f-0000-4000-8000-000000000001")'
        ' (name "x") (hatch edge 0.5)'
        " (keepout (tracks allowed) (vias allowed) (pads allowed)"
        " (copperpour allowed) (footprints not_allowed))"
        " (polygon (pts (xy 1 1) (xy 2 1) (xy 2 2))))\n)\n"
    ))  # fmt: skip
    a, b = routed_items(pcb)[:2]
    edits = to_json(
        [Lock((a.uuid,)), Remove(("0f0f0f0f-0000-4000-8000-000000000001",))]
    )
    _run({"pcb": str(pcb), "edits": edits}, "apply")
    got = {i.uuid: i.locked for i in routed_items(pcb)}
    assert got[a.uuid] and not got[b.uuid]
    assert load_pcb(pcb).zone_outlines == ()
    _run({"pcb": str(pcb), "edits": to_json([Lock((a.uuid,), locked=False)])}, "apply")
    assert not {i.uuid: i.locked for i in routed_items(pcb)}[a.uuid]


def test_a_track_edit_travels_as_json():
    from kforge.board.edits import AddTrack, SetTrack

    assert to_json([AddTrack((0, 0), (1, 0), 200, "F.Cu", "GND")]) == [
        {"op": "add_track", "start": [0, 0], "end": [1, 0], "width": 200,
         "layer": "F.Cu", "net": "GND", "locked": False},
    ]  # fmt: skip
    assert to_json([SetTrack("a", (0, 0), (2, 0), 300)]) == [
        {"op": "set_track", "uuid": "a", "start": [0, 0], "end": [2, 0], "width": 300},
    ]


def _tracks(pcb):
    from kforge.sexpr import parse_file

    out = {}
    for n in parse_file(pcb).all("segment"):
        start, end = n.need("start").atoms(), n.need("end").atoms()
        out[(*start, *end, n.need("layer").atom())] = (
            n.need("width").atom(),
            n.need("net").atom(),
        )
    return out


def _check_track_edits(pcb, run):
    """Set one track's ends and width and add another, on any backend."""
    from kforge.board.edits import AddTrack, SetTrack

    first = next(i for i in routed_items(pcb) if i.kind == "segment" and i.net)
    assert first.ends is not None
    ax, ay, bx, by = first.ends
    edits = [
        SetTrack(first.uuid, (ax, ay), (bx, by), 777_000),
        AddTrack((1_000_000, 2_000_000), (3_000_000, 2_000_000), 333_000, "B.Cu",
                 first.net),
    ]  # fmt: skip
    run(edits)
    got = _tracks(pcb)
    mm = [f"{v / 1e6:g}" for v in (ax, ay, bx, by)]
    assert got[(*mm, _layer_of(pcb, first.uuid))][0] == "0.777"
    assert got[("1", "2", "3", "2", "B.Cu")] == ("0.333", first.net)


def _layer_of(pcb, uuid):
    from kforge.sexpr import parse_file

    for n in parse_file(pcb).all("segment"):
        if n.need("uuid").atom() == uuid:
            return n.need("layer").atom()
    raise AssertionError(uuid)


@pytest.mark.kicad
def test_apply_sets_and_adds_tracks(tmp_path):
    from kforge.board import _run

    src = __import__("pathlib").Path(__file__).parent.parent / "examples/qwiic-power"
    pcb = tmp_path / "qwiic-power.kicad_pcb"
    pcb.write_bytes((src / "qwiic-power.kicad_pcb").read_bytes())
    _check_track_edits(
        pcb, lambda edits: _run({"pcb": str(pcb), "edits": to_json(edits)}, "apply")
    )


def test_a_via_edit_travels_as_json():
    from kforge.board.edits import SetVia

    assert to_json([SetVia("v", (1, 2), 600, 300)]) == [
        {"op": "set_via", "uuid": "v", "at": [1, 2], "width": 600, "drill": 300},
    ]


def _vias(pcb):
    from kforge.sexpr import parse_file

    return {
        n.need("uuid").atom(): (
            tuple(n.need("at").atoms()[:2]),
            n.need("size").atom(),
            n.need("drill").atom(),
            n.need("net").atom(),
        )
        for n in parse_file(pcb).all("via")
    }


def _check_via_edits(pcb, run):
    """Move one via and give it a new size, on any backend."""
    from kforge.board.edits import SetVia

    via = next(i for i in routed_items(pcb) if i.kind == "via")
    assert via.at is not None
    before = _vias(pcb)
    run([SetVia(via.uuid, (via.at[0] + 250_000, via.at[1]), 700_000, 350_000)])
    after = _vias(pcb)
    x = f"{(via.at[0] + 250_000) / 1e6:g}"
    y = f"{via.at[1] / 1e6:g}"
    assert after[via.uuid] == ((x, y), "0.7", "0.35", before[via.uuid][3])
    assert {k: v for k, v in after.items() if k != via.uuid} == {
        k: v for k, v in before.items() if k != via.uuid
    }


@pytest.mark.kicad
def test_apply_moves_and_resizes_a_via(tmp_path):
    from kforge.board import _run

    src = __import__("pathlib").Path(__file__).parent.parent / "examples/qwiic-power"
    pcb = tmp_path / "qwiic-power.kicad_pcb"
    pcb.write_bytes((src / "qwiic-power.kicad_pcb").read_bytes())
    _check_via_edits(
        pcb, lambda edits: _run({"pcb": str(pcb), "edits": to_json(edits)}, "apply")
    )


def test_an_added_via_travels_as_json():
    from kforge.board.edits import AddVia

    assert to_json(
        [AddVia((1, 2), 600, 300, "GND"), AddVia((3, 4), 300, 100, "A", layers=("B.Cu", "In2.Cu"))]
    ) == [
        {"op": "add_via", "at": [1, 2], "width": 600, "drill": 300, "net": "GND",
         "locked": False, "layers": []},
        {"op": "add_via", "at": [3, 4], "width": 300, "drill": 100, "net": "A",
         "locked": False, "layers": ["B.Cu", "In2.Cu"]},
    ]  # fmt: skip


def _check_added_via(pcb, run):
    """Add a through via, on any backend: on every copper layer, at its
    place, size and net."""
    from kforge.board.edits import AddVia
    from kforge.sexpr import parse_file

    before = _vias(pcb)
    run([AddVia((3_000_000, 4_000_000), 650_000, 350_000, "GND")])
    after = _vias(pcb)
    (new,) = [u for u in after if u not in before]
    assert after[new][:3] == (("3", "4"), "0.65", "0.35")
    node = next(n for n in parse_file(pcb).all("via") if n.need("uuid").atom() == new)
    assert node.need("layers").atoms() == ["F.Cu", "B.Cu"]
    assert all(before[u] == after[u] for u in before)


@pytest.mark.kicad
@pytest.mark.pcbnew
def test_apply_adds_a_via(tmp_path):
    from kforge.board import _run

    src = __import__("pathlib").Path(__file__).parent.parent / "examples/qwiic-power"
    pcb = tmp_path / "qwiic-power.kicad_pcb"
    pcb.write_bytes((src / "qwiic-power.kicad_pcb").read_bytes())
    _check_added_via(
        pcb, lambda edits: _run({"pcb": str(pcb), "edits": to_json(edits)}, "apply")
    )


@pytest.mark.kicad
def test_apply_adds_a_locked_track_and_via(tmp_path):
    """fanout's stubs and vias are added locked, on either backend, so the
    router keeps them and unroute leaves them."""
    from kforge.board import _run
    from kforge.board.edits import AddTrack, AddVia

    src = __import__("pathlib").Path(__file__).parent.parent / "examples/qwiic-power"
    pcb = tmp_path / "qwiic-power.kicad_pcb"
    pcb.write_bytes((src / "qwiic-power.kicad_pcb").read_bytes())
    before = {i.uuid for i in routed_items(pcb)}
    edits = [
        AddTrack((1_000_000, 2_000_000), (3_000_000, 2_000_000), 200_000, "F.Cu",
                 "GND", locked=True),
        AddVia((3_000_000, 2_000_000), 600_000, 300_000, "GND", locked=True),
        AddTrack((1_000_000, 5_000_000), (3_000_000, 5_000_000), 200_000, "F.Cu",
                 "GND"),
    ]  # fmt: skip
    _run({"pcb": str(pcb), "edits": to_json(edits)}, "apply")
    new = {(i.kind, i.ends or i.at): i.locked
           for i in routed_items(pcb) if i.uuid not in before}  # fmt: skip
    assert new == {
        ("segment", (1_000_000, 2_000_000, 3_000_000, 2_000_000)): True,
        ("via", (3_000_000, 2_000_000)): True,
        ("segment", (1_000_000, 5_000_000, 3_000_000, 5_000_000)): False,
    }
