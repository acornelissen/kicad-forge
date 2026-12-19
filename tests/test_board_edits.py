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
@pytest.mark.pcbnew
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
@pytest.mark.pcbnew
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
