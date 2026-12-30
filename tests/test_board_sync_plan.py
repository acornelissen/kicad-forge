"""kforge.board.sync_plan: what board sync changes, decided in kforge from
the netlist, the board as kforge reads it and the libraries, with no KiCad.
"""

from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.board.edits import (
    AddFootprint,
    AddNets,
    AddShape,
    AddZone,
    Describe,
    Edit,
    EnableLayers,
    NewBoard,
    Park,
    Place,
    Remove,
    SetLayerType,
    SetOrigin,
    UpdateFootprint,
    to_json,
)
from kforge.board.sync_plan import moved_fields, nm, plan_sync, read_board
from kforge.model.footprint_lib import own_exclusions
from tests.typing_helpers import only

R0603 = """(footprint "R_0603"
\t(attr smd)
\t(pad "1" smd roundrect (at -0.825 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask"))
\t(pad "2" smd roundrect (at 0.825 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask"))
)
"""
TESTPAD = """(footprint "TP"
\t(attr smd exclude_from_pos_files exclude_from_bom)
\t(pad "1" smd circle (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask"))
)
"""

# A board as KiCad 10 writes it after a sync of PLAN: R1 placed, the frame
# at (20, 38) mm, a 40 x 30 mm outline, GND poured on In1.Cu.
BOARD = """(kicad_pcb
\t(version 20260206)
\t(generator "pcbnew")
\t(general (thickness 1.6))
\t(layers
\t\t(0 "F.Cu" signal)
\t\t(4 "In1.Cu" power)
\t\t(6 "In2.Cu" signal)
\t\t(2 "B.Cu" signal)
\t\t(25 "Edge.Cuts" user)
\t)
\t(setup (aux_axis_origin 20 38) (grid_origin 20 38))
\t(footprint "lib:R_0603"
\t\t(layer "F.Cu")
\t\t(uuid "f0000000-0000-4000-8000-000000000001")
\t\t(at 30 28 90)
\t\t(property "Reference" "R1" (at 0 -1.43 90) (layer "F.SilkS"))
\t\t(property "Value" "10k" (at 0 1.43 90) (layer "F.Fab"))
\t\t(property "Datasheet" "" (at 0 0 90) (layer "F.Fab") (hide yes))
\t\t(property "LCSC" "C25804" (at 0 0 90) (layer "F.SilkS") (hide yes))
\t\t(path "/aaaa")
\t\t(sheetname "/")
\t\t(sheetfile "b.kicad_sch")
\t\t(attr smd)
\t\t(pad "1" smd roundrect (at -0.825 0 90) (size 0.8 0.95) (layers "F.Cu") (net "GND"))
\t\t(pad "2" smd roundrect (at 0.825 0 90) (size 0.8 0.95) (layers "F.Cu") (net "VCC"))
\t)
\t(gr_line (start 20 38) (end 60 38) (stroke (width 0.05) (type default))
\t\t(layer "Edge.Cuts") (uuid "e0000000-0000-4000-8000-000000000001"))
\t(gr_line (start 60 38) (end 60 8) (stroke (width 0.05) (type default))
\t\t(layer "Edge.Cuts") (uuid "e0000000-0000-4000-8000-000000000002"))
\t(gr_line (start 60 8) (end 20 8) (stroke (width 0.05) (type default))
\t\t(layer "Edge.Cuts") (uuid "e0000000-0000-4000-8000-000000000003"))
\t(gr_line (start 20 8) (end 20 38) (stroke (width 0.05) (type default))
\t\t(layer "Edge.Cuts") (uuid "e0000000-0000-4000-8000-000000000004"))
\t(zone (net "GND") (layer "In1.Cu") (uuid "a0000000-0000-4000-8000-000000000001")
\t\t(name "kforge:plane:GND") (hatch edge 0.5)
\t\t(connect_pads (clearance 0.25)) (min_thickness 0.25)
\t\t(fill (thermal_gap 0.25) (thermal_bridge_width 0.25))
\t\t(polygon (pts (xy 20 38) (xy 60 38) (xy 60 8) (xy 20 8))))
)
"""

SQUARE = [
    {"kind": "line", "x1": 0, "y1": 0, "x2": 40, "y2": 0, "target": "Edge.Cuts"},
    {"kind": "line", "x1": 40, "y1": 0, "x2": 40, "y2": 30, "target": "Edge.Cuts"},
    {"kind": "line", "x1": 40, "y1": 30, "x2": 0, "y2": 30, "target": "Edge.Cuts"},
    {"kind": "line", "x1": 0, "y1": 30, "x2": 0, "y2": 0, "target": "Edge.Cuts"},
]
GND_PLANE = {
    "kind": "plane", "net": "GND", "layer": "In1.Cu", "box": [0, 0, 40, 30],
    "clearance_mm": 0.25, "min_width_mm": 0.25, "thermal_gap_mm": 0.25,
    "spoke_mm": 0.25,
}  # fmt: skip


def _lib(tmp_path):
    lib = tmp_path / "lib.pretty"
    lib.mkdir(parents=True)
    (lib / "R_0603.kicad_mod").write_text(R0603)
    (lib / "TP.kicad_mod").write_text(TESTPAD)
    return str(lib)


def _part(lib, ref, value="10k", footprint="lib:R_0603", **more):
    return {
        "ref": ref,
        "value": value,
        "footprint": footprint,
        "lib_dir": lib,
        "fields": {"Datasheet": "", "LCSC": "C25804"},
        "dnp": False,
        "exclude_from_bom": False,
        "path": "/aaaa" if ref == "R1" else f"/{ref.lower()}",
        "sheet": "/",
        "sheet_file": "b.kicad_sch",
        "no_model": False,
        **more,
    }


def _plan(tmp_path, components, *, pads=None, placements=None, **more):
    return {
        "pcb": str(tmp_path / "b.kicad_pcb"),
        "create": {"copper_layers": 4, "thickness_mm": 0.8},
        "refresh": False,
        "components": components,
        "pads": pads if pads is not None else {"R1": {"1": "GND", "2": "VCC"}},
        "shapes": SQUARE,
        "frame": {"x0_mm": 20.0, "y0_mm": 38.0},
        "placements": placements if placements is not None else {"R1": [10, 10, 90, "F"]},
        "areas": [GND_PLANE],
        "power_layers": ["In1.Cu"],
        **more,
    }  # fmt: skip


def _board(tmp_path, text=BOARD):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(text)
    return pcb


def test_a_new_board_is_made_whole(tmp_path):
    lib = _lib(tmp_path)
    plan = _plan(tmp_path, [_part(lib, "R1"), _part(lib, "R2")],
                 pads={"R1": {"1": "GND", "2": "VCC"}, "R2": {"1": "GND"}})  # fmt: skip
    p = plan_sync(plan)
    kinds = [type(e) for e in p.edits]
    assert kinds[:3] == [NewBoard, SetOrigin, AddNets]
    assert p.edits[0] == NewBoard(copper_layers=4, thickness_nm=800_000)
    assert p.edits[1] == SetOrigin(20_000_000, 38_000_000)
    assert p.edits[2] == AddNets(("GND", "VCC"))
    r1, r2 = [e for e in p.edits if isinstance(e, AddFootprint)]
    # Placements are in the drawing's frame, mm with y up: KiCad's nm, y down.
    assert r1.place == Place(30_000_000, 28_000_000, 90.0, back=False)
    assert r2.place is None and r2.at == (20_000_000, 38_000_000)
    assert dict(r2.describe.pads) == {"1": "GND"}
    assert Park(("R2",), (20_000_000, 38_000_000)) in p.edits
    assert SetLayerType("In1.Cu", "power") in p.edits
    assert sum(isinstance(e, AddShape) for e in p.edits) == 4
    assert p.report == {"added": ["R1", "R2"], "replaced": [], "removed": [],
                        "placed": ["R1"], "parked": ["R2"]}  # fmt: skip
    (zone,) = p.zones
    assert zone == AddZone(
        name="kforge:plane:GND", layers=("In1.Cu",),
        points=((20_000_000, 38_000_000), (60_000_000, 38_000_000),
                (60_000_000, 8_000_000), (20_000_000, 8_000_000)),
        net="GND", clearance=250_000, min_width=250_000, thermal_gap=250_000,
        spoke=250_000,
    )  # fmt: skip
    assert p.frame == (20_000_000, 38_000_000)


def test_a_sync_that_finds_the_board_as_it_should_be_plans_nothing(tmp_path):
    """A re-sync with no change used to redraw the outline and every zone
    with new ids each time; now it writes nothing at all."""
    lib = _lib(tmp_path)
    _board(tmp_path)
    p = plan_sync(_plan(tmp_path, [_part(lib, "R1")]))
    assert p.edits == [] and p.zones == []
    assert p.report["placed"] == ["R1"] and p.report["added"] == []


def test_a_changed_value_or_net_redescribes_the_part_in_place(tmp_path):
    lib = _lib(tmp_path)
    _board(tmp_path)
    p = plan_sync(
        _plan(
            tmp_path,
            [_part(lib, "R1", value="4k7")],
            pads={"R1": {"1": "GND", "2": "VBAT"}},
        )
    )
    assert p.edits[0] == AddNets(("VBAT",))
    (update,) = p.edits[1:]
    assert isinstance(update, UpdateFootprint)
    assert update.uuid == "f0000000-0000-4000-8000-000000000001"
    assert update.describe.value == "4k7"
    assert dict(update.describe.pads) == {"1": "GND", "2": "VBAT"}


def test_a_moved_placement_moves_the_part(tmp_path):
    lib = _lib(tmp_path)
    _board(tmp_path)
    p = plan_sync(
        _plan(tmp_path, [_part(lib, "R1")], placements={"R1": [10, 10, 0, "B"]})
    )
    (update,) = p.edits
    assert isinstance(update, UpdateFootprint)
    assert update.place == Place(30_000_000, 28_000_000, 0.0, back=True)


def test_a_new_footprint_replaces_the_old_and_a_part_gone_is_removed(tmp_path):
    lib = _lib(tmp_path)
    _board(tmp_path)
    p = plan_sync(
        _plan(
            tmp_path,
            [_part(lib, "TP1", footprint="lib:TP")],
            pads={"TP1": {"1": "GND"}},
            placements={},
        )
    )
    added = [e for e in p.edits if isinstance(e, AddFootprint)]
    assert [a.describe.ref for a in added] == ["TP1"]
    assert Remove(("f0000000-0000-4000-8000-000000000001",)) in p.edits
    assert p.report["removed"] == ["R1"] and p.report["parked"] == ["TP1"]
    # A test pad keeps itself out of the BOM and the position files.
    assert added[0].describe.out_of_bom and added[0].describe.out_of_pos
    lib2 = _lib(tmp_path / "x")
    p = plan_sync(_plan(tmp_path, [_part(lib2, "R1", footprint="lib:TP")],
                        pads={"R1": {"1": "GND"}}))  # fmt: skip
    (add,) = [e for e in p.edits if isinstance(e, AddFootprint)]
    assert add.replaces == "f0000000-0000-4000-8000-000000000001"
    assert p.report["replaced"] == ["R1"]


def test_refresh_reloads_every_footprint(tmp_path):
    lib = _lib(tmp_path)
    _board(tmp_path)
    p = plan_sync({**_plan(tmp_path, [_part(lib, "R1")]), "refresh": True})
    (add,) = p.edits
    assert isinstance(add, AddFootprint) and add.replaces
    assert p.report["replaced"] == ["R1"]


def test_a_locked_part_the_placements_would_move_stops_the_sync(tmp_path):
    lib = _lib(tmp_path)
    _board(
        tmp_path,
        BOARD.replace('(layer "F.Cu")\n', '(layer "F.Cu")\n\t\t(locked yes)\n', 1),
    )
    with pytest.raises(ForgeError, match="R1 is locked on the board"):
        plan_sync(
            _plan(tmp_path, [_part(lib, "R1")], placements={"R1": [11, 10, 90, "F"]})
        )
    # Replayed where it already is, it passes.
    assert plan_sync(_plan(tmp_path, [_part(lib, "R1")])).edits == []


def test_a_changed_outline_is_redrawn_whole(tmp_path):
    lib = _lib(tmp_path)
    _board(tmp_path)
    wider = [dict(s) for s in SQUARE]
    wider[0]["x2"] = 41
    p = plan_sync(_plan(tmp_path, [_part(lib, "R1")], shapes=wider))
    assert p.edits[0] == Remove(tuple(f"e0000000-0000-4000-8000-00000000000{i}"
                                      for i in range(1, 5)))  # fmt: skip
    assert sum(isinstance(e, AddShape) for e in p.edits) == 4


def test_kforges_zones_are_redrawn_when_they_are_not_what_the_sync_asks(tmp_path):
    lib = _lib(tmp_path)
    _board(tmp_path)
    thinner = {**GND_PLANE, "clearance_mm": 0.3}
    p = plan_sync(_plan(tmp_path, [_part(lib, "R1")], areas=[thinner]))
    assert p.zones[0] == Remove(("a0000000-0000-4000-8000-000000000001",))
    redrawn = p.zones[1]
    assert isinstance(redrawn, AddZone)
    assert redrawn.clearance == 300_000
    # A zone no longer asked for is taken out.
    p = plan_sync(_plan(tmp_path, [_part(lib, "R1")], areas=[]))
    assert p.zones == [Remove(("a0000000-0000-4000-8000-000000000001",))]


def test_a_plane_poured_at_another_minimum_width_is_redrawn(tmp_path):
    lib = _lib(tmp_path)
    _board(tmp_path)
    finer = {**GND_PLANE, "min_width_mm": 0.1}
    p = plan_sync(_plan(tmp_path, [_part(lib, "R1")], areas=[finer]))
    redrawn = p.zones[1]
    assert isinstance(redrawn, AddZone) and redrawn.min_width == 100_000


def test_a_pad_to_join_whole_is_set_once_and_never_unset(tmp_path):
    """A pad joined whole on the board and not named may be someone's own
    choice in KiCad, so the sync leaves it."""
    lib = _lib(tmp_path)
    _board(tmp_path)
    p = plan_sync(_plan(tmp_path, [_part(lib, "R1", solid=("1",))]))
    (update,) = p.edits
    assert isinstance(update, UpdateFootprint) and update.describe.solid == ("1",)
    at = BOARD.index('(pad "1"')
    end = BOARD.index("(net", at)
    joined = BOARD[:end] + "(zone_connect 2) " + BOARD[end:]
    _board(tmp_path, joined)
    assert plan_sync(_plan(tmp_path, [_part(lib, "R1", solid=("1",))])).edits == []
    assert plan_sync(_plan(tmp_path, [_part(lib, "R1")])).edits == []


def test_zones_named_under_the_old_prefix_are_still_ours(tmp_path):
    pcb = _board(tmp_path, BOARD.replace('"kforge:plane:GND"', '"forge:plane:GND"'))
    assert [u for u, _ in read_board(pcb).zones] == [
        "a0000000-0000-4000-8000-000000000001"
    ]
    pcb = _board(tmp_path, BOARD.replace('"kforge:plane:GND"', '"GND"'))
    assert read_board(pcb).zones == []


def test_a_plane_on_a_layer_the_board_lacks_is_refused_before_anything_is_written(
    tmp_path,
):
    """pcbnew drew such a zone on a layer the board does not have, or left
    the layer out, and saved the board."""
    lib = _lib(tmp_path)
    plan = _plan(tmp_path, [_part(lib, "R1")], areas=[{**GND_PLANE, "layer": "In1.Cu"}])
    plan["create"] = {"copper_layers": None, "thickness_mm": None}
    with pytest.raises(ForgeError, match="In1.Cu is not a copper layer of the board"):
        plan_sync(plan)


def test_a_rule_area_keeps_out_what_its_kind_says(tmp_path):
    lib = _lib(tmp_path)
    areas = [
        {"kind": "keepout", "name": "TALL", "box": [1, 1, 5, 5]},
        {"kind": "parts", "name": "FPC", "box": [0, 0, 2, 2],
         "points": [[0, 0], [2, 0], [2, 2]]},
    ]  # fmt: skip
    keepout, parts = only(
        plan_sync(_plan(tmp_path, [_part(lib, "R1")], areas=areas)).zones, AddZone
    )
    assert keepout.rule_area and keepout.layers == ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    assert set(keepout.forbid) == {"tracks", "vias", "pads", "zones"}
    assert parts.layers == ("F.Cu", "B.Cu") and parts.forbid == ("footprints",)
    assert len(parts.points) == 3


def test_the_frame_is_the_one_kept_for_the_board(tmp_path):
    """A frame recorded in the project wins over a Drill/Place origin the
    person moved since; a board from before either is placed afresh."""
    lib = _lib(tmp_path)
    pcb = _board(
        tmp_path, BOARD.replace("(aux_axis_origin 20 38)", "(aux_axis_origin 5 5)")
    )
    pcb.with_suffix(".kicad_pro").write_text(
        '{"text_variables": {"KFORGE_FRAME_NM": "20000000,38000000"}}'
    )
    assert plan_sync(_plan(tmp_path, [_part(lib, "R1")])).edits == []
    pcb.with_suffix(".kicad_pro").unlink()
    p = plan_sync(_plan(tmp_path, [_part(lib, "R1")]))
    assert p.frame == (5_000_000, 5_000_000)
    _board(tmp_path, BOARD.replace("(aux_axis_origin 20 38)", "(aux_axis_origin 0 0)"))
    assert (
        SetOrigin(20_000_000, 38_000_000)
        in plan_sync(_plan(tmp_path, [_part(lib, "R1")])).edits
    )


def test_positions_are_converted_as_pcbnew_converts_them():
    """FromMM truncates; kforge's plans have always been converted so, and a
    board KiCad 10 wrote must read back as the same nanometre."""
    assert nm(8.2) == 8_199_999  # 8.2 * 1e6 is 8199999.999999999
    assert nm(0.25) == 250_000


def test_a_footprint_from_before_kicad_6_that_calls_itself_virtual_excludes_itself(
    tmp_path,
):
    old = tmp_path / "old.kicad_mod"
    old.write_text('(module "X" (layer F.Cu) (attr virtual))')
    assert own_exclusions(old) == (True, True)
    (tmp_path / "r.kicad_mod").write_text(R0603)
    assert own_exclusions(tmp_path / "r.kicad_mod") == (False, False)


def test_every_new_edit_travels_as_json(tmp_path):
    lib = _lib(tmp_path)
    plan = _plan(tmp_path, [_part(lib, "R1")])
    p = plan_sync(plan)
    out = to_json(p.edits + p.zones)
    assert [e["op"] for e in out][:3] == ["new_board", "set_origin", "add_nets"]
    fp = next(e for e in out if e["op"] == "add_footprint")
    assert fp["describe"]["fields"] == [["Datasheet", ""], ["LCSC", "C25804"]]
    assert fp["place"] == {
        "x": 30_000_000,
        "y": 28_000_000,
        "rotation": 90.0,
        "back": False,
    }


def test_a_drawing_on_a_layer_the_board_has_not_turned_on_turns_it_on(tmp_path):
    """pcbnew drew dyad.ink's keepouts on User.5 to User.8, which a new
    board leaves off: the drawings were in the file but did not show, and
    KiCad 11 refuses them."""
    lib = _lib(tmp_path)
    shapes = [
        *SQUARE,
        {**SQUARE[0], "target": "User.5"},
        {**SQUARE[1], "target": "User.1"},
    ]
    p = plan_sync(_plan(tmp_path, [_part(lib, "R1")], shapes=shapes))
    assert EnableLayers(("User.5",)) in p.edits
    assert p.edits.index(EnableLayers(("User.5",))) < min(
        i for i, e in enumerate(p.edits) if isinstance(e, AddShape)
    )
    _board(tmp_path)
    p = plan_sync(_plan(tmp_path, [_part(lib, "R1")], shapes=shapes))
    assert EnableLayers(("User.1", "User.5")) in p.edits
    assert not any(
        isinstance(e, EnableLayers)
        for e in plan_sync(_plan(tmp_path, [_part(lib, "R1")])).edits
    )


# --- the fields a sync keeps

KICAD11 = Path(__file__).parent / "fixtures" / "kicad11"


def _update(board, ref, fields=(), place=None):
    """The update sync plans for `ref` on `board`, saying `fields`."""
    fp = next(f for f in board.footprints if f.ref == ref)
    said = Describe(
        ref=ref, value=fp.value, fields=tuple(fields), path="", sheet="",
        sheet_file="", dnp=False, out_of_bom=False, out_of_pos=False, pads=(),
        no_model=False,
    )  # fmt: skip
    return UpdateFootprint(fp.uuid, said, place)


def test_a_fields_place_reads_the_same_from_kicad_10_and_11():
    """KiCad 11 writes a footprint's own items in its frame; a field's
    (at X Y A) was already: X Y in the part's frame, A on the board."""
    old = read_board(KICAD11 / "fields-10.kicad_pcb")
    new = read_board(KICAD11 / "fields-11.kicad_pcb")
    assert {f.ref: f.labels for f in old.footprints} == {
        f.ref: f.labels for f in new.footprints
    }
    j1 = next(f for f in old.footprints if f.ref == "J1")
    # J1 is turned 90; its reference reads level on the board.
    assert j1.labels["Reference"] == (3_000_000, 2_000_000, 270.0, "F.SilkS", False)
    assert j1.labels["Value"][2] == 315.0


def test_fields_kicad_turned_in_an_update_are_found():
    """KiCad 11.0.0-rc1 sets a footprint's text from its API without its
    angle (fixed after rc1): sync's update of three parts turned every
    field of each to the part's own angle. fields-11-synced is that board."""
    before = read_board(KICAD11 / "fields-11.kicad_pcb")
    after = read_board(KICAD11 / "fields-11-synced.kicad_pcb")
    edits = [_update(before, ref) for ref in ("J1", "R1", "U1")]
    assert moved_fields(before, after, edits) == ["J1", "R1", "U1"]
    # Only the parts the sync updated are its to answer for.
    assert moved_fields(before, after, edits[1:2]) == ["R1"]
    assert moved_fields(before, after, []) == []


def test_fields_kicad_10_kept_in_an_update_pass():
    """The same sync on KiCad 10 changes the values and hides U1's LCSC
    field, as sync says, and keeps every field where it was."""
    before = read_board(KICAD11 / "fields-10.kicad_pcb")
    after = read_board(KICAD11 / "fields-10-synced.kicad_pcb")
    edits = [_update(before, "J1"), _update(before, "R1"),
             _update(before, "U1", [("LCSC", "C46749")])]  # fmt: skip
    assert moved_fields(before, after, edits) == []
    # A field sync does not hide, hidden, is a change it did not mean.
    edits[2] = _update(before, "U1")
    assert moved_fields(before, after, edits) == ["U1"]


def test_a_replaced_part_answers_for_its_reference_label_only():
    """A footprint reloaded from its library takes the library's fields,
    but keeps the old copy's reference label (ipc._keep_label)."""
    before = read_board(KICAD11 / "fields-11.kicad_pcb")
    after = read_board(KICAD11 / "fields-11-synced.kicad_pcb")
    old = {f.ref: f.uuid for f in before.footprints}
    replace: list[Edit] = [
        AddFootprint("lib:X", "lib", _update(before, ref).describe, replaces=old[ref])
        for ref in ("J1", "C1")
    ]
    # C1's label was not touched; J1's was turned.
    assert moved_fields(before, after, replace) == ["J1"]


def test_a_part_the_sync_flips_is_not_held_to_its_old_fields():
    """Flipping a part mirrors its fields; where they end is KiCad's."""
    before = read_board(KICAD11 / "fields-11.kicad_pcb")
    after = read_board(KICAD11 / "fields-11-synced.kicad_pcb")
    u1 = next(f for f in before.footprints if f.ref == "U1")
    front = Place(*u1.at, rotation=u1.rotation, back=False)
    assert moved_fields(before, after, [_update(before, "U1", place=front)]) == []
