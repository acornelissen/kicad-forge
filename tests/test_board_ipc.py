"""The KiCad 11 backend (kforge.board.ipc)."""

import shutil
from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board import ipc

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "qwiic-power"


class _Id:
    def __init__(self, value):
        self.value = value


class _Item:
    def __init__(self, uuid):
        self.id = _Id(uuid)
        self.locked = False


class _Board:
    def __init__(self, tracks, vias, zones=()):
        self.tracks, self.vias = [_Item(u) for u in tracks], [_Item(u) for u in vias]
        self.zones = [_Item(u) for u in zones]
        self.removed, self.updated, self.saved = [], [], False

    def get_tracks(self):
        return self.tracks

    def get_vias(self):
        return self.vias

    def get_zones(self):
        return self.zones

    def update_items(self, items):
        self.updated += [(i.id.value, i.locked) for i in items]

    def remove_items(self, items):
        self.removed += [i.id.value for i in items]

    def save(self):
        self.saved = True


def test_apply_removes_the_named_items_and_saves():
    board = _Board(["t1", "t2"], ["v1"])
    report = ipc.apply(board, [{"op": "remove", "uuids": ["t2", "v1"]}])
    assert board.removed == ["t2", "v1"] and board.saved
    assert report == {"applied": 2}


def test_apply_changes_nothing_when_an_item_is_not_there():
    board = _Board(["t1"], [])
    with pytest.raises(ForgeError, match="no track, via or zone gone"):
        ipc.apply(board, [{"op": "remove", "uuids": ["t1", "gone"]}])
    assert board.removed == [] and not board.saved


def test_apply_locks_and_removes_zones_too():
    board = _Board(["t1", "t2"], ["v1"], zones=["z1"])
    report = ipc.apply(
        board,
        [{"op": "lock", "uuids": ["t1", "v1"], "locked": True},
         {"op": "remove", "uuids": ["z1"]},
         {"op": "lock", "uuids": ["t2"], "locked": False}],
    )  # fmt: skip
    assert board.updated == [("t1", True), ("v1", True), ("t2", False)]
    assert board.removed == ["z1"] and board.saved
    assert report == {"applied": 4}


def test_a_step_not_moved_yet_is_refused():
    with pytest.raises(ForgeError, match="board sync does not run on KiCad 11"):
        ipc.IpcBackend().run({"pcb": "x.kicad_pcb"}, "sync")


@pytest.mark.kicad
@pytest.mark.ipc
def test_unroute_on_kicad_11(tmp_path):
    """The whole path on a real KiCad 11: kforge decides, the headless
    api-server removes, kicad-cli refills, and kforge reads the result."""
    from kforge.board import unroute
    from kforge.board.edits import routed_items

    for f in EXAMPLE.glob("qwiic-power.kicad_*"):
        shutil.copy(f, tmp_path / f.name)
    pcb = tmp_path / "qwiic-power.kicad_pcb"
    before = routed_items(pcb)
    nets = sorted({i.net for i in before if i.net})
    report = unroute(pcb, nets=[nets[0]])
    after = routed_items(pcb)
    assert {i.uuid for i in after} == {i.uuid for i in before if i.net != nets[0]}
    assert report.removed_tracks + report.removed_vias == len(before) - len(after) > 0
    assert '(generator_version "11.' in pcb.read_text()


@pytest.mark.kicad
@pytest.mark.ipc
def test_clean_on_kicad_11(tmp_path):
    """Strip the tracks from the vias' nets, so the vias dangle; clean on
    KiCad 11 takes them out through the IPC backend, judged by kicad-cli's
    own DRC."""
    from kforge.board import _run, clean
    from kforge.board.edits import Remove, routed_items, to_json
    from kforge.kicad import drc_json

    for f in EXAMPLE.glob("qwiic-power.kicad_*"):
        shutil.copy(f, tmp_path / f.name)
    pcb = tmp_path / "qwiic-power.kicad_pcb"
    items = routed_items(pcb)
    nets = {i.net for i in items if i.kind == "via"}
    tracks = [i for i in items if i.kind != "via" and i.net in nets]
    edits = to_json([Remove(tuple(i.uuid for i in tracks))])
    _run({"pcb": str(pcb), "edits": edits}, "apply")

    def dangling():
        return [v for v in drc_json(pcb)["violations"] if v["type"] == "via_dangling"]

    assert dangling()
    report = clean(pcb)
    assert report.vias > 0 and dangling() == []
