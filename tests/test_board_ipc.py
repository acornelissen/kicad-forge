"""The KiCad 11 backend (kforge.board.ipc)."""

import shutil
from pathlib import Path
from typing import Any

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

    # An uuid not among the routing is looked for among these too.
    def get_footprints(self):
        return []

    def get_shapes(self):
        return []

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
    with pytest.raises(ForgeError, match="board stitch does not run on KiCad 11"):
        ipc.IpcBackend().run({"pcb": "x.kicad_pcb"}, "stitch")


class _Library:
    def __init__(self, nickname, status):
        self.nickname, self.status = nickname, status


class _Libraries:
    """A headless KiCad 11 reading its footprint libraries in the
    background: each poll answers with the next of the given states."""

    def __init__(self, *polls):
        self.polls, self.asked = list(polls), []

    def get_library_statuses(self, types=None):
        self.asked.append(types)
        state = self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]
        return [_Library(n, s) for n, s in state.items()]


# KiCad's LibraryLoadStatus, by number: none, invalid (not reached yet),
# loading, loaded, error.
_INVALID, _LOADING, _LOADED, _ERROR = 1, 2, 3, 4


def test_footprints_wait_until_every_library_is_read():
    """KiCad 11.0.0-rc1 reads its libraries in a thread pool, a few at a
    time, and calls a library it has not reached yet invalid: a moment with
    none loading is not the end of the load (kipy's wait_for_libraries
    stopped there, and a footprint was then not found)."""
    kicad = _Libraries(
        {"Resistor_SMD": _INVALID, "LED_SMD": _INVALID},
        {"Resistor_SMD": _INVALID, "LED_SMD": _LOADING},
        {"Resistor_SMD": _INVALID, "LED_SMD": _LOADED},
        {"Resistor_SMD": _LOADING, "LED_SMD": _LOADED},
        {"Resistor_SMD": _LOADED, "LED_SMD": _LOADED},
        {"Resistor_SMD": _INVALID, "LED_SMD": _INVALID},
    )
    ipc._wait_for_footprints(kicad, timeout_s=10, poll_s=0)
    assert len(kicad.asked) == 5
    assert set(kicad.asked) == {ipc._FOOTPRINT}


def test_a_library_kicad_could_not_read_does_not_hold_up_the_rest():
    kicad = _Libraries({"Resistor_SMD": _LOADED, "Broken": _ERROR})
    ipc._wait_for_footprints(kicad, timeout_s=10, poll_s=0)
    assert len(kicad.asked) == 1


def test_footprints_not_read_in_time_are_refused_by_name():
    kicad = _Libraries({"Resistor_SMD": _LOADED, "LED_SMD": _INVALID})
    with pytest.raises(ForgeError, match=r"LED_SMD") as err:
        ipc._wait_for_footprints(kicad, timeout_s=0, poll_s=0)
    assert "Resistor_SMD" not in str(err.value)


@pytest.mark.kicad
@pytest.mark.ipc
def test_the_library_states_kforge_waits_on_are_kipys():
    from kipy.proto.common.types.library_types_pb2 import (
        LibraryLoadStatus,
        LibraryType,
    )

    assert (ipc._FOOTPRINT, ipc._LOADED, ipc._ERROR) == (
        LibraryType.LT_FOOTPRINT,
        LibraryLoadStatus.LLS_LOADED,
        LibraryLoadStatus.LLS_ERROR,
    )
    assert (_INVALID, _LOADING) == (
        LibraryLoadStatus.LLS_INVALID,
        LibraryLoadStatus.LLS_LOADING,
    )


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


FIX = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.kicad
@pytest.mark.ipc
def test_sync_on_kicad_11(tmp_path):
    """board sync on KiCad 11: a new board with its stackup, parts on their
    nets, the outline, a plane and a keepout; a sync with nothing to change
    writes nothing, and the same sync on another copy gives the same bytes."""
    import re

    from kforge.board import sync
    from kforge.model.from_pcb import load_pcb
    from kforge.sch.netlist import load_netlist_file

    small = FIX / "render" / "small.net"
    kw: dict[str, Any] = {
        "outline": FIX / "board" / "outline.dxf",
        "layer_map": {"OUTLINE": "Edge.Cuts"},
        "placements": {"J1": (5.0, 15.0, 90.0, "F"), "U1": (20.0, 15.0, 0.0, "B")},
        "copper_layers": 4,
        "thickness_mm": 0.8,
        "zones": {"GND": "In1.Cu"},
        "power_layers": ["In1.Cu"],
        "keepouts": ["KEEPOUT_TALL"],
    }
    boards = []
    for name in ("a", "b"):
        pcb = tmp_path / name / "small.kicad_pcb"
        pcb.parent.mkdir()
        sync(small, pcb, **kw)
        boards.append(pcb.read_bytes())
    assert boards[0] == boards[1]
    sync(small, pcb, **kw)
    assert pcb.read_bytes() == boards[1]

    design = load_pcb(pcb)
    netlist = load_netlist_file(small)
    assert set(design.parts) == set(netlist.components)
    want = {node: net.name.lstrip("/") for net in netlist.nets for node in net.nodes}
    got = {
        (p.ref, land.number): land.net.lstrip("/")
        for p in design.parts.values()
        for land in p.lands
        if land.net
    }
    assert got == want
    assert design.parts["U1"].side == "B" and design.parts["J1"].rotation_deg == 90
    assert design.stackup.copper_layers == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    assert design.stackup.board_thickness_mm == 0.8
    text = pcb.read_text()
    assert '(generator_version "11.' in text
    assert '"In1.Cu" power)' in text
    (plane,) = [z for z in design.zone_outlines if z.net == "GND"]
    assert plane.layers == ("In1.Cu",) and plane.is_filled
    assert sum(z.is_keepout for z in design.zone_outlines) == 1
    assert len(re.findall(r'\(layer "Edge.Cuts"\)', text)) >= 4


def _rc1() -> bool:
    import subprocess

    from kforge.kicad import kicad_cli

    about = subprocess.run(
        [kicad_cli(), "version", "--format", "about"],
        capture_output=True, text=True, check=False,
    ).stdout  # fmt: skip
    return "11.0.0-rc1" in about


@pytest.mark.kicad
@pytest.mark.ipc
def test_sync_on_kicad_11_keeps_every_field_where_it_was(tmp_path):
    """A sync that changes three parts' values keeps their fields where
    they were. KiCad 11.0.0-rc1 sets a footprint's text through its API
    without its angle (fixed after rc1), so there sync refuses, names the
    parts, and leaves the board as it was."""
    from kforge.board import sync
    from kforge.board.sync_plan import read_board

    pcb = tmp_path / "fields.kicad_pcb"
    pcb.write_bytes((FIX / "kicad11" / "fields-11.kicad_pcb").read_bytes())
    before = pcb.read_bytes()
    if _rc1():
        with pytest.raises(ForgeError, match=r"3 parts \(J1, R1, U1\)"):
            sync(FIX / "kicad11" / "fields.net", pcb)
        assert pcb.read_bytes() == before
        return
    was = {f.ref: f for f in read_board(pcb).footprints}
    sync(FIX / "kicad11" / "fields.net", pcb)
    now = {f.ref: f for f in read_board(pcb).footprints}
    assert (now["J1"].value, now["U1"].value) == ("CONN4", "NE555")
    for ref in ("J1", "R1", "U1"):
        kept = {k: v for k, v in was[ref].labels.items() if k != "LCSC"}
        assert {k: now[ref].labels[k] for k in kept} == kept


@pytest.mark.kicad
@pytest.mark.ipc
def test_widen_on_kicad_11(tmp_path):
    """board widen on KiCad 11: kforge decides each width from the file,
    the api-server sets them and adds the stubs into narrow pads, and the
    same widen on another copy gives the same bytes."""
    from kforge.board import widen
    from kforge.board.edits import AddTrack, SetTrack
    from kforge.board.widen_plan import plan_widen
    from kforge.sexpr import parse_file

    boards = []
    for name in ("a", "b"):
        d = tmp_path / name
        d.mkdir()
        for f in EXAMPLE.glob("qwiic-power.kicad_*"):
            shutil.copy(f, d / f.name)
        boards.append(d / "qwiic-power.kicad_pcb")
    edits, _ = plan_widen(boards[0], ["VBUS", "3V3"], 800_000, 50_000)
    assert any(isinstance(e, AddTrack) for e in edits)
    for pcb in boards:
        widen(pcb, ["VBUS", "3V3"], width_mm=0.8)
    got = {}
    for n in parse_file(boards[0]).all("segment"):
        start, end = n.need("start").atoms(), n.need("end").atoms()
        nm = tuple(round(float(v) * 1e6) for v in (*start, *end))
        got[nm] = round(float(n.need("width").atom()) * 1e6)
    for e in edits:
        assert isinstance(e, (AddTrack, SetTrack)), e
        assert got[(*e.start, *e.end)] == e.width, e
    assert sum(isinstance(e, SetTrack) for e in edits) > 0
    assert '(generator_version "11.' in boards[0].read_text()
    assert boards[0].read_bytes() == boards[1].read_bytes()


def _fixvias_copy(folder: Path) -> Path:
    """tests/fixtures/board/fixvias.kicad_pcb (the qwiic example with a GND
    via planted in C1's GND pad and another shrunk to 0.5/0.25 mm, by KiCad
    10's pcbnew) beside the example's project and rules."""
    folder.mkdir()
    shutil.copy(FIX / "board" / "fixvias.kicad_pcb", folder / "fixvias.kicad_pcb")
    for ext in ("kicad_pro", "kicad_dru"):
        shutil.copy(EXAMPLE / f"qwiic-power.{ext}", folder / f"fixvias.{ext}")
    return folder / "fixvias.kicad_pcb"


@pytest.mark.kicad
@pytest.mark.ipc
def test_fixvias_on_kicad_11(tmp_path):
    """board fixvias on KiCad 11: kforge decides each via's change from the
    file, the api-server moves and grows the vias and adds the joining
    track, and the same run on another copy gives the same bytes."""
    from kforge.board import fixvias
    from kforge.board.edits import AddTrack, SetVia
    from kforge.board.fixvias_plan import plan_fixvias
    from kforge.sexpr import parse_file

    boards = [_fixvias_copy(tmp_path / name) for name in ("a", "b")]
    plan = plan_fixvias(boards[0], [])
    moves = [e for e in plan.edits if isinstance(e, SetVia)]
    assert len(moves) == 2 and any(isinstance(e, AddTrack) for e in plan.edits)
    for pcb in boards:
        report = fixvias(pcb)
        assert report.vias == 2 and report.unplaced == []
    got = {
        n.need("uuid").atom(): (
            tuple(round(float(v) * 1e6) for v in n.need("at").atoms()[:2]),
            round(float(n.need("size").atom()) * 1e6),
            round(float(n.need("drill").atom()) * 1e6),
        )
        for n in parse_file(boards[0]).all("via")
    }
    for e in moves:
        assert got[e.uuid] == (e.at, e.width, e.drill)
    assert '(generator_version "11.' in boards[0].read_text()
    assert boards[0].read_bytes() == boards[1].read_bytes()


@pytest.mark.kicad
@pytest.mark.ipc
def test_stitch_on_kicad_11(tmp_path):
    """board stitch on KiCad 11: kforge picks the via spot and its track
    from the file, the api-server adds them, kicad-cli refills, and the
    same stitch on another copy gives the same bytes."""
    from kforge.board import stitch
    from kforge.board.edits import AddVia
    from kforge.board.stitch_plan import plan_stitch
    from kforge.sexpr import parse_file

    boards = []
    for name in ("a", "b"):
        d = tmp_path / name
        d.mkdir()
        for f in EXAMPLE.glob("qwiic-power.kicad_*"):
            shutil.copy(f, d / f.name)
        boards.append(d / "qwiic-power.kicad_pcb")
    target = {"kind": "near_pad", "ref": "C1", "pad": "2"}
    plan = plan_stitch(boards[0], [target], (600_000, 300_000), 250_000, 3_000_000, 0)
    (via,) = [e for e in plan.edits if isinstance(e, AddVia)]
    for pcb in boards:
        report = stitch(pcb, ["GND"], pads=["C1:2"], have_mm=0.0)
        assert report.vias == 1 and report.tracks == 1 and report.unplaced == []
    got = {
        (
            tuple(round(float(v) * 1e6) for v in n.need("at").atoms()[:2]),
            round(float(n.need("size").atom()) * 1e6),
            round(float(n.need("drill").atom()) * 1e6),
            tuple(n.need("layers").atoms()),
        )
        for n in parse_file(boards[0]).all("via")
    }
    assert (via.at, via.width, via.drill, ("F.Cu", "B.Cu")) in got
    assert '(generator_version "11.' in boards[0].read_text()
    assert boards[0].read_bytes() == boards[1].read_bytes()


@pytest.mark.kicad
@pytest.mark.ipc
def test_fanout_on_kicad_11(tmp_path):
    """board fanout on KiCad 11: kforge picks each stub and via from the
    file, the api-server adds them locked, and the same fanout on another
    copy gives the same bytes."""
    from kforge.board import fanout
    from kforge.board.edits import AddVia, routed_items
    from kforge.board.fanout_plan import plan_fanout

    boards = []
    for name in ("a", "b"):
        d = tmp_path / name
        d.mkdir()
        for f in EXAMPLE.glob("qwiic-power.kicad_*"):
            shutil.copy(f, d / f.name)
        boards.append(d / "qwiic-power.kicad_pcb")
    plan = plan_fanout(boards[0], ["J1"], [])
    assert any(isinstance(e, AddVia) for e in plan.edits)
    for pcb in boards:
        report = fanout(pcb, ["J1"])
        assert report.vias > 0
    locked = {i.ends or i.at for i in routed_items(boards[0]) if i.locked}
    # What KiCad's DRC took out again is not there.
    taken = {u.split(" ")[0] for u in report.unplaced if u.endswith("(DRC)")}
    for g in plan.added:
        if g["label"] not in taken:
            assert tuple(g["track"]) in locked and tuple(g["via"]) in locked, g
    assert '(generator_version "11.' in boards[0].read_text()
    assert boards[0].read_bytes() == boards[1].read_bytes()


@pytest.mark.kicad
@pytest.mark.ipc
def test_fixvias_with_a_plane_net_on_kicad_11(tmp_path):
    """fixvias --plane-net runs stitch after it, which now runs on KiCad 11
    too: it used to be refused there."""
    from kforge.board import fixvias
    from kforge.kicad import drc_json

    pcb = _fixvias_copy(tmp_path / "a")
    report = fixvias(pcb, plane_nets=["GND"])
    assert report.vias == 2 and report.unplaced == []
    assert not any(
        "[GND]" in i["description"]
        for v in drc_json(pcb).get("unconnected_items", [])
        for i in v["items"]
    )
    assert '(generator_version "11.' in pcb.read_text()
