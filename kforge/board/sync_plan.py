"""What board sync changes, decided in kforge.

kforge.board.sync turns the netlist, the outline and the placements into a
plan (a JSON-able dict). This module reads the board as it is with kforge's
own reader and the footprint libraries' files, and turns the plan into
primitive edits (kforge.board.edits) that either backend carries out:
pcbnew on KiCad 10, the IPC API on KiCad 11.

Only what differs is changed. A sync that finds the board as the plan wants
it plans no edit at all, and the board file is not written.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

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
)
from kforge.board.project import kept_frame
from kforge.model.footprint_lib import own_exclusions
from kforge.model.from_pcb import _copper_layers, _net, _net_names, placement
from kforge.sexpr import Node, parse_file

# What a pad's (zone_connect ...) says when a zone joins it whole.
_JOINED_WHOLE = "2"

# A drawing kforge drew is the one the plan asks for when every point is
# this close: KiCad keeps an arc as its centre and recomputes the point
# between its ends, a nanometre or two from the one it was given.
_SAME_NM = 50


def nm(mm: float) -> int:
    """Millimetres to KiCad's nanometres as pcbnew's FromMM converts them,
    truncating: every position sync plans has always been converted so."""
    return int(float(mm) * 1e6)


def _file_nm(text: str) -> int:
    """A length the board file gives in millimetres, in nanometres as
    KiCad reads it back."""
    return round(float(text) * 1e6)


def _pt(origin: tuple[int, int], x: float, y: float) -> tuple[int, int]:
    """A point in the drawing's frame (mm, y up) in KiCad's (nm, y down)."""
    return origin[0] + nm(x), origin[1] - nm(y)


# ---------------------------------------------------------------- the board


@dataclass
class Footprint:
    """A footprint as the board file has it."""

    uuid: str
    ref: str
    fpid: str
    locked: bool
    at: tuple[int, int]
    rotation: float
    back: bool
    value: str
    fields: dict[str, tuple[str, bool]]  # name -> (text, hidden)
    path: str
    sheet: str
    sheet_file: str
    attrs: frozenset[str]
    pads: tuple[tuple[str, str], ...]  # (number, net or "")
    has_models: bool
    solid: tuple[bool, ...] = ()  # of each pad: joined whole by its own setting
    # name -> where the field sits: x, y in the part's own frame (nm), its
    # angle to the part, its layer, whether hidden
    labels: dict[str, tuple[int, int, float, str, bool]] = field(default_factory=dict)


@dataclass
class Drawing:
    """One of the board's own drawings (not a footprint's)."""

    uuid: str
    layer: str
    kind: str  # "line", "circle", "arc", or the file's own word for others
    points: tuple[tuple[int, int], ...]
    width: int | None


@dataclass
class Board:
    footprints: list[Footprint] = field(default_factory=list)
    drawings: list[Drawing] = field(default_factory=list)
    # kforge's own zones, each as (uuid, _key)
    zones: list[tuple[str, tuple]] = field(default_factory=list)
    aux_origin: tuple[int, int] = (0, 0)
    layer_types: dict[str, str] = field(default_factory=dict)
    copper: tuple[str, ...] = ()
    nets: set[str] = field(default_factory=set)


def _uuid(node: Node) -> str:
    u = node.first("uuid") or node.first("tstamp")
    return u.atom() if u is not None and u.atoms() else ""


def _hidden(node: Node) -> bool:
    hide = node.first("hide")
    if hide is not None:
        return not hide.atoms() or hide.atom() == "yes"
    return "hide" in node.atoms()


def _xy(node: Node | None) -> tuple[int, int] | None:
    if node is None or len(node.atoms()) < 2:
        return None
    return _file_nm(node.atom(0)), _file_nm(node.atom(1))


def _width(node: Node) -> int | None:
    stroke = node.first("stroke")
    w = (stroke.first("width") if stroke is not None else None) or node.first("width")
    return _file_nm(w.atom()) if w is not None and w.atoms() else None


def _footprint(fp: Node, names: dict[str, str]) -> Footprint:
    at = placement(fp) or (0.0, 0.0, 0.0)
    layer = fp.first("layer")
    attr = fp.first("attr")
    lock = fp.first("locked")
    fields = {}
    labels = {}
    for p in fp.all("property"):
        a = p.atoms()
        if len(a) >= 2:
            fields[a[0]] = (a[1], _hidden(p))
            labels[a[0]] = _label(p, at[2])

    def text(head: str) -> str:
        n = fp.first(head)
        return n.atom() if n is not None and n.atoms() else ""

    pads, solid = [], []
    for pad in fp.all("pad"):
        a = pad.atoms()
        join = pad.first("zone_connect")
        solid.append(join is not None and join.atoms() == [_JOINED_WHOLE])
        pads.append((a[0] if a else "", _net(pad.first("net"), names) or ""))
    return Footprint(
        uuid=_uuid(fp),
        ref=fields.get("Reference", ("", False))[0],
        fpid=fp.atom() if fp.atoms() else "",
        locked=(lock is not None and lock.atoms() == ["yes"]) or "locked" in fp.atoms(),
        at=(round(at[0] * 1e6), round(at[1] * 1e6)),
        rotation=at[2],
        back=layer is not None and layer.atoms() == ["B.Cu"],
        value=fields.get("Value", ("", False))[0],
        fields=fields,
        path=text("path"),
        sheet=text("sheetname"),
        sheet_file=text("sheetfile"),
        attrs=frozenset(attr.atoms()) if attr is not None else frozenset(),
        pads=tuple(pads),
        has_models=fp.first("model") is not None,
        solid=tuple(solid),
        labels=labels,
    )


def _label(prop: Node, turn: float) -> tuple[int, int, float, str, bool]:
    """Where a footprint's field sits. KiCad 10 and 11 alike write its
    (at X Y A) with X Y in the footprint's frame and A on the board's."""
    at = prop.first("at")
    a = at.atoms() if at is not None else []
    xy = _xy(at) or (0, 0)
    angle = float(a[2]) if len(a) > 2 else 0.0
    layer = prop.first("layer")
    return (
        xy[0],
        xy[1],
        round((angle - turn) % 360.0, 6),
        layer.atom() if layer is not None and layer.atoms() else "",
        _hidden(prop),
    )


_SHAPE_POINTS = {
    "gr_line": ("line", ("start", "end")),
    "gr_circle": ("circle", ("center", "end")),
    "gr_arc": ("arc", ("start", "mid", "end")),
}
# The board's own drawings, as pcbnew's GetDrawings() holds them.
_DRAWINGS = ("dimension", "target", "image", "table", "barcode")


def _drawing(node: Node) -> Drawing | None:
    if not (node.head.startswith("gr_") or node.head in _DRAWINGS):
        return None
    layer = node.first("layer")
    if layer is None or not layer.atoms():
        return None
    kind, heads = _SHAPE_POINTS.get(node.head, (node.head, ()))
    points = tuple(_xy(node.first(h)) for h in heads)
    if any(p is None for p in points):
        kind, points = node.head, ()
    return Drawing(
        uuid=_uuid(node),
        layer=layer.atom(),
        kind=kind,
        points=tuple(p for p in points if p is not None),
        width=_width(node),
    )


def _layer_set(names, copper: tuple[str, ...]) -> frozenset[str]:
    out = set()
    for name in names:
        if name == "*.Cu":
            out |= set(copper)
        elif name == "F&B.Cu":
            out |= {"F.Cu", "B.Cu"}
        else:
            out.add(name)
    return frozenset(out)


# What a rule area's (keepout ...) calls each thing it may forbid.
_KEEPOUT = {"tracks": "tracks", "vias": "vias", "pads": "pads",
            "copperpour": "zones", "footprints": "footprints"}  # fmt: skip


def _key(name, layers, points, net="", priority=0, full_pads=False, clearance=0,
         min_width=0, thermal_gap=0, spoke=0, rule_area=False, forbid=frozenset()) -> tuple:  # fmt: skip
    """What kforge sets on one of its zones, to compare the board's with
    the plan's. A rule area's copper settings are not kforge's."""
    if rule_area:
        return (name, layers, points, "", 0, False, 0, 0, 0, 0, True, frozenset(forbid))
    return (name, layers, points, net, priority, full_pads, clearance,
            min_width, thermal_gap, spoke, False, frozenset())  # fmt: skip


def _zone_key(zone: Node, copper: tuple[str, ...]) -> tuple:
    """A kforge zone on the board, as _key."""
    layers = zone.first("layers") or zone.first("layer")
    name = zone.first("name")
    polygon = zone.first("polygon")
    pts = polygon.first("pts") if polygon is not None else None
    points = tuple(
        p for xy in (pts.all("xy") if pts is not None else []) if (p := _xy(xy))
    )
    common = (
        name.atom() if name is not None and name.atoms() else "",
        _layer_set(layers.atoms() if layers is not None else (), copper),
        points,
    )
    keepout = zone.first("keepout")
    if keepout is not None:
        forbid = {
            what
            for word, what in _KEEPOUT.items()
            if (n := keepout.first(word)) is not None and n.atoms() == ["not_allowed"]
        }
        return _key(*common, rule_area=True, forbid=frozenset(forbid))

    def mm(node: Node | None, head: str) -> int:
        n = node.first(head) if node is not None else None
        return _file_nm(n.atom()) if n is not None and n.atoms() else 0

    pri = zone.first("priority")
    pads = zone.first("connect_pads")
    fill = zone.first("fill")
    net = zone.first("net_name") or zone.first("net")
    return _key(
        *common,
        net=net.atom() if net is not None and net.atoms() else "",
        priority=int(pri.atom()) if pri is not None and pri.atoms() else 0,
        full_pads=pads is not None and pads.atoms() == ["yes"],
        clearance=mm(pads, "clearance"),
        min_width=mm(zone, "min_thickness"),
        thermal_gap=mm(fill, "thermal_gap"),
        spoke=mm(fill, "thermal_bridge_width"),
    )


def _add_zone_key(z: AddZone, copper: tuple[str, ...]) -> tuple:
    return _key(z.name, _layer_set(z.layers, copper), z.points, z.net, z.priority,
                z.full_pads, z.clearance, z.min_width, z.thermal_gap, z.spoke, z.rule_area,
                frozenset(z.forbid))  # fmt: skip


def _is_kforge(name: str) -> bool:
    # Boards synced while the command was `forge` carry forge: names.
    return name.startswith(("kforge:", "forge:"))


def read_board(pcb: Path) -> Board:
    """The board as sync needs it."""
    root = parse_file(Path(pcb))
    names = _net_names(root)
    copper = _copper_layers(root)
    board = Board(copper=copper, nets=set(names.values()))
    layers = root.first("layers")
    for entry in layers.items if layers is not None else []:
        if isinstance(entry, Node) and len(entry.atoms()) >= 2:
            board.layer_types[entry.atom(0)] = entry.atom(1)
    setup = root.first("setup")
    aux = _xy(setup.first("aux_axis_origin")) if setup is not None else None
    board.aux_origin = aux or (0, 0)
    for item in root.items:
        if not isinstance(item, Node):
            continue
        if item.head == "footprint":
            fp = _footprint(item, names)
            board.footprints.append(fp)
            board.nets |= {net for _, net in fp.pads if net}
        elif item.head == "zone":
            name = item.first("name")
            net = item.first("net_name") or item.first("net")
            if net is not None and net.atoms():
                board.nets.add(_net(net, names) or "")
            if name is not None and name.atoms() and _is_kforge(name.atom()):
                board.zones.append((_uuid(item), _zone_key(item, copper)))
        elif item.head in ("segment", "arc", "via"):
            board.nets.add(_net(item.first("net"), names) or "")
        elif (d := _drawing(item)) is not None:
            board.drawings.append(d)
    board.nets.discard("")
    return board


def moved_fields(before: Board, after: Board, edits: list[Edit]) -> list[str]:
    """The parts whose fields a sync's edits moved, turned, put on another
    layer or hid where the sync did not mean to, by reference. An updated
    part keeps every field where it was, hiding only those the netlist
    names; a replaced part keeps its reference label (ipc._keep_label). A
    part the sync flips is not judged: a flip mirrors its fields."""
    old = {fp.uuid: fp for fp in before.footprints}
    now = {fp.ref: fp for fp in after.footprints}
    moved = []
    for e in edits:
        if isinstance(e, UpdateFootprint):
            was = old[e.uuid]
            names = tuple(was.labels)
        elif isinstance(e, AddFootprint) and e.replaces:
            was = old[e.replaces]
            names = ("Reference",) if "Reference" in was.labels else ()
        else:
            continue
        if e.place is not None and e.place.back != was.back:
            continue
        hidden = {k for k, _ in e.describe.fields}
        saved = now.get(was.ref)
        for name in names:
            a = was.labels[name]
            b = saved.labels.get(name) if saved is not None else None
            if (
                b is None
                or abs(a[0] - b[0]) > 1
                or abs(a[1] - b[1]) > 1
                or _turn(a[2], b[2]) > 1e-3
                or a[3] != b[3]
                or (name not in hidden and a[4] != b[4])
            ):
                moved.append(was.ref)
                break
    return sorted(moved)


# ---------------------------------------------------------------- the plan


@dataclass
class SyncPlan:
    edits: list[Edit]  # the parts, nets, layers and drawings
    zones: list[Edit]  # kforge's zones, redrawn on the board as saved
    report: dict[str, list[str]]
    frame: tuple[int, int]  # the drawing frame's origin, nm


def _describe(comp: dict, pads: dict[str, str]) -> Describe:
    name = comp["footprint"].partition(":")[2]
    own_bom, own_pos = own_exclusions(Path(comp["lib_dir"]) / f"{name}.kicad_mod")
    # Each exclusion is the library footprint's own (a test pad, a net tie)
    # or the netlist's, set both ways on every sync. A DNP part stays in the
    # BOM, marked DNP, as KiCad's parity check expects, but is not placed;
    # a part out of the BOM is not bought, so it is not placed either.
    out_of_bom = bool(own_bom or comp["exclude_from_bom"])
    return Describe(
        ref=comp["ref"],
        value=comp["value"],
        fields=tuple(sorted(comp["fields"].items())),
        path=comp.get("path") or "",
        sheet=comp.get("sheet") or "",
        sheet_file=comp.get("sheet_file") or "",
        dnp=bool(comp["dnp"]),
        out_of_bom=out_of_bom,
        out_of_pos=bool(own_pos or comp["dnp"] or out_of_bom),
        pads=tuple(sorted(pads.items())),
        no_model=bool(comp.get("no_model")),
        solid=tuple(comp.get("solid") or ()),
    )


def _turn(a: float, b: float) -> float:
    d = (a - b) % 360.0
    return min(d, 360.0 - d)


def _placed(fp: Footprint, place: Place) -> bool:
    return (
        fp.at == (place.x, place.y)
        and _turn(fp.rotation, place.rotation) < 1e-6
        and fp.back == place.back
    )


def _unchanged(fp: Footprint, d: Describe, place: Place | None) -> bool:
    """Whether the footprint already says all `d` says and sits at `place`."""
    if fp.value != d.value:
        return False
    if any(fp.fields.get(k) != (v, True) for k, v in d.fields):
        return False
    if d.path and (fp.path, fp.sheet, fp.sheet_file) != (d.path, d.sheet, d.sheet_file):
        return False
    flags = ("dnp" in fp.attrs, "exclude_from_bom" in fp.attrs,
             "exclude_from_pos_files" in fp.attrs)  # fmt: skip
    if flags != (d.dnp, d.out_of_bom, d.out_of_pos):
        return False
    nets = dict(d.pads)
    if any(net != nets.get(number, "") for number, net in fp.pads):
        return False
    if d.no_model and fp.has_models:
        return False
    whole = zip(fp.pads, fp.solid, strict=True)
    if any(number in d.solid and not joined for (number, _), joined in whole):
        return False
    return place is None or _placed(fp, place)


def _shape(s: dict, origin: tuple[int, int]) -> AddShape:
    width = nm(0.05) if s["target"] == "Edge.Cuts" else nm(0.1)
    if s["kind"] == "line":
        pts = (_pt(origin, s["x1"], s["y1"]), _pt(origin, s["x2"], s["y2"]))
    elif s["kind"] == "circle":
        pts = (_pt(origin, s["cx"], s["cy"]), _pt(origin, s["cx"] + s["r"], s["cy"]))
    else:
        a0, a1 = math.radians(s["start_deg"]), math.radians(s["end_deg"])
        if a1 < a0:
            a1 += 2 * math.pi
        am = (a0 + a1) / 2
        cx, cy, r = s["cx"], s["cy"], s["r"]
        pts = tuple(
            _pt(origin, cx + r * math.cos(a), cy + r * math.sin(a))
            for a in (a0, am, a1)
        )
    return AddShape(layer=s["target"], kind=s["kind"], points=pts, width=width)


def _near(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return abs(a[0] - b[0]) <= _SAME_NM and abs(a[1] - b[1]) <= _SAME_NM


def _drawn(d: Drawing, s: AddShape) -> bool:
    """Whether the drawing on the board is the shape the plan asks for."""
    if (d.layer, d.kind, d.width) != (s.layer, s.kind, s.width):
        return False
    if len(d.points) != len(s.points):
        return False
    if s.kind == "circle":
        return (
            _near(d.points[0], s.points[0])
            and abs(math.dist(*d.points) - math.dist(*s.points)) <= _SAME_NM
        )
    ends = [d.points[0], d.points[-1]]
    if not (_near(ends[0], s.points[0]) and _near(ends[1], s.points[-1])) and not (
        _near(ends[1], s.points[0]) and _near(ends[0], s.points[-1])
    ):
        return False
    return s.kind != "arc" or _near(d.points[1], s.points[1])


def _same_drawings(now: list[Drawing], want: list[AddShape]) -> bool:
    left = list(now)
    for s in want:
        hit = next((d for d in left if _drawn(d, s)), None)
        if hit is None:
            return False
        left.remove(hit)
    return not left


# The layers other than copper a new board has turned on, in KiCad 10 and 11.
_NEW_BOARD_LAYERS = (
    "F.Adhes", "B.Adhes", "F.Paste", "B.Paste", "F.SilkS", "B.SilkS", "F.Mask",
    "B.Mask", "Dwgs.User", "Cmts.User", "Eco1.User", "Eco2.User", "Edge.Cuts",
    "Margin", "F.CrtYd", "B.CrtYd", "F.Fab", "B.Fab", "User.1", "User.2",
    "User.3", "User.4",
)  # fmt: skip


def _new_copper(count: int | None) -> tuple[str, ...]:
    n = int(count or 2)
    return ("F.Cu", *(f"In{i}.Cu" for i in range(1, n - 1)), "B.Cu")


def _layers(names, copper: tuple[str, ...]) -> tuple[str, ...]:
    """The layers, each a copper layer the board has. pcbnew took a layer
    the board did not enable and drew nothing on it, or a zone without it."""
    for name in names:
        if name not in copper:
            raise ForgeError(
                f"{name} is not a copper layer of the board, which has "
                f"{', '.join(copper)}; a new board's count is --copper-layers"
            )
    return tuple(names)


def _zones(plan: dict, origin, copper, nets: set[str]) -> list[AddZone]:
    """kforge's zones, as the plan's areas ask for them."""
    out = []
    for a in plan["areas"]:
        x0, y0, x1, y1 = a["box"]
        # A loop drawn as a polygon (a parts keep-out, a pour) keeps its
        # shape; anything else is the box round it.
        corners = a.get("points") or ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        points = tuple(_pt(origin, x, y) for x, y in corners)
        if a["kind"] in ("plane", "pour"):
            if a["net"] not in nets:
                raise ForgeError(f"no net {a['net']} for a {a['kind']}")
            # A pour sits over the planes, its pads joined whole, not by
            # spokes: it is there to carry current.
            out.append(
                AddZone(
                    name=f"kforge:{a['kind']}:{a['net']}",
                    layers=_layers(a["layer"].split(","), copper),
                    points=points,
                    net=a["net"],
                    priority=1 if a["kind"] == "pour" else 0,
                    full_pads=a["kind"] == "pour",
                    clearance=nm(a["clearance_mm"]),
                    min_width=nm(a["min_width_mm"]),
                    thermal_gap=nm(a["thermal_gap_mm"]),
                    spoke=nm(a["spoke_mm"]),
                )
            )
        elif a["kind"] == "parts":
            # Footprints out, copper in: tracks may run under an FPC.
            out.append(
                AddZone(
                    name=f"kforge:parts-keepout:{a['name']}",
                    layers=("F.Cu", "B.Cu"),
                    points=points,
                    rule_area=True,
                    forbid=("footprints",),
                )
            )
        else:
            out.append(
                AddZone(
                    name=f"kforge:keepout:{a['name']}",
                    layers=copper,
                    points=points,
                    rule_area=True,
                    forbid=("tracks", "vias", "pads", "zones"),
                )
            )
    return out


def _held(on_board: dict[str, Footprint], placements: dict, origin) -> list[str]:
    """Locked parts the placements would move. A lock is someone saying "do
    not move this"; a placement that puts it where it already is passes,
    since the same placement file is replayed on every sync."""
    held = []
    for ref, (x, y, rot, side) in sorted(placements.items()):
        fp = on_board.get(ref)
        if fp is None or not fp.locked:
            continue
        to = _pt(origin, x, y)
        stays = (
            abs(fp.at[0] - to[0]) <= nm(0.001)
            and abs(fp.at[1] - to[1]) <= nm(0.001)
            and _turn(fp.rotation, float(rot)) < 0.01
            and fp.back == (side == "B")
        )
        if not stays:
            held.append(ref)
    return held


def plan_sync(plan: dict) -> SyncPlan:
    """The edits that make the board what `plan` (kforge.board.sync's) asks.
    Raises ForgeError, before anything is written, on what cannot be done."""
    pcb = Path(plan["pcb"])
    created = not pcb.exists()
    board = Board() if created else read_board(pcb)
    edits: list[Edit] = []
    create = plan["create"]
    if created:
        thickness = create.get("thickness_mm")
        edits.append(
            NewBoard(
                copper_layers=create.get("copper_layers"),
                thickness_nm=nm(thickness) if thickness else None,
            )
        )
        board.copper = _new_copper(create.get("copper_layers"))
        board.layer_types = {name: "signal" for name in board.copper}
        board.layer_types |= dict.fromkeys(_NEW_BOARD_LAYERS, "user")

    # The drawing frame's origin. It used to be kept in the Drill/Place
    # origin alone, which is the person's to move before exporting; it is
    # still set when the frame is first made, so drill and placement files
    # start from the drawing's corner, and after that the frame is the one
    # recorded in the project (kforge.board.project).
    frame = (nm(plan["frame"]["x0_mm"]), nm(plan["frame"]["y0_mm"]))
    kept = None if created else kept_frame(pcb)
    if kept:
        origin = (int(kept[0]), int(kept[1]))
    elif created or board.aux_origin == (0, 0):
        origin = frame
        edits.append(SetOrigin(*frame))
    else:
        origin = board.aux_origin

    wanted = {c["ref"]: c for c in plan["components"]}
    # By reference, the last of any two alike, as pcbnew's own sync found it.
    on_board = {fp.ref: fp for fp in board.footprints}
    removed = sorted(set(on_board) - set(wanted))
    gone = [on_board.pop(ref).uuid for ref in removed]
    placements = plan["placements"]
    held = _held(on_board, placements, origin)
    if held:
        raise ForgeError(
            ", ".join(held)
            + (" is" if len(held) == 1 else " are")
            + " locked on the board and the placements would move "
            + ("it" if len(held) == 1 else "them")
            + ". Unlock in KiCad, or take the part out of the placement file"
        )

    needed = sorted({n for pads in plan["pads"].values() for n in pads.values()})
    missing = tuple(n for n in needed if n not in board.nets)
    if missing:
        edits.append(AddNets(missing))
    added, replaced = [], []
    for ref in sorted(wanted):
        comp = wanted[ref]
        old = on_board.get(ref)
        describe = _describe(comp, plan["pads"].get(ref, {}))
        p = placements.get(ref)
        place = (
            Place(*_pt(origin, p[0], p[1]), rotation=float(p[2]), back=p[3] == "B")
            if p
            else None
        )
        if old is not None and old.fpid == comp["footprint"] and not plan["refresh"]:
            if not _unchanged(old, describe, place):
                edits.append(UpdateFootprint(old.uuid, describe, place))
            continue
        edits.append(
            AddFootprint(
                footprint=comp["footprint"],
                lib_dir=comp["lib_dir"],
                describe=describe,
                at=origin,
                place=place,
                replaces=old.uuid if old is not None else "",
            )
        )
        (replaced if old is not None else added).append(ref)

    parked = sorted(r for r in added if r not in placements)
    if parked:
        edits.append(Park(tuple(parked), origin))
    for name in plan.get("power_layers", []):
        _layers([name], board.copper)
        if board.layer_types.get(name) != "power":
            edits.append(SetLayerType(name, "power"))
    if plan["shapes"]:
        want = [_shape(s, origin) for s in plan["shapes"]]
        targets = {s.layer for s in want}
        # pcbnew draws on a layer the board has not turned on, where the
        # drawing does not show; KiCad 11 refuses it.
        off = sorted(
            n for n in targets - set(board.layer_types) if not n.endswith(".Cu")
        )
        if off:
            edits.append(EnableLayers(tuple(off)))
        now = [d for d in board.drawings if d.layer in targets]
        if not _same_drawings(now, want):
            if now:
                edits.append(Remove(tuple(d.uuid for d in now)))
            edits += want
    if gone:
        edits.append(Remove(tuple(gone)))

    zones = _zones(plan, origin, board.copper, board.nets | set(needed))
    zone_edits: list[Edit] = []
    if Counter(k for _, k in board.zones) != Counter(
        _add_zone_key(z, board.copper) for z in zones
    ):
        if board.zones:
            zone_edits.append(Remove(tuple(u for u, _ in board.zones)))
        zone_edits += zones
    return SyncPlan(
        edits=edits,
        zones=zone_edits,
        report={
            "added": added,
            "replaced": replaced,
            "removed": removed,
            "placed": sorted(placements),
            "parked": parked,
        },
        frame=origin,
    )
