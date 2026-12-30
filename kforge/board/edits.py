"""Board edits as data: what a step decides, apart from what carries it out.

A step reads the board with kforge's own reader, decides what changes, and
hands the backend a list of edits to apply in one save (kforge.board's
"apply" mode). Each backend, pcbnew's SWIG bindings on KiCad 10 and
KiCad's IPC API on 11, needs only to carry out these few primitives, not
each step's whole logic: that is what lets one step move to KiCad 11
without the rest.

Items are named by KiCad's own uuid, which both backends can look up. A
footprint an apply adds has no uuid kforge knows yet: within that apply it
is named by its reference. Lengths and positions are integer nanometres in
KiCad's own frame, as both backends count.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from kforge.model.from_pcb import _net, _net_names
from kforge.sexpr import Node, parse_file


@dataclass(frozen=True)
class Remove:
    """Delete the items with these uuids: tracks, arcs, vias, zones (a rule
    area is a zone), footprints, or the board's own drawings. Each must be
    on the board. Footprints go last, once every other edit is made."""

    uuids: tuple[str, ...]


@dataclass(frozen=True)
class Lock:
    """Lock the tracks, arcs and vias with these uuids, or with
    locked=False let them go. Each must be on the board."""

    uuids: tuple[str, ...]
    locked: bool = True


@dataclass(frozen=True)
class NewBoard:
    """Start the board where there is none. Comes first, and only then."""

    copper_layers: int | None = None
    thickness_nm: int | None = None


@dataclass(frozen=True)
class SetOrigin:
    """Put the drill/place origin and the grid origin here."""

    x: int
    y: int


@dataclass(frozen=True)
class SetLayerType:
    """Give a copper layer a type: "power" marks it a plane for the
    router."""

    layer: str
    kind: str


@dataclass(frozen=True)
class EnableLayers:
    """Turn on layers the board does not use yet, so that what is drawn on
    them shows and KiCad 11 accepts it."""

    layers: tuple[str, ...]


@dataclass(frozen=True)
class AddNets:
    """Nets the board does not have yet, for the pads that follow."""

    names: tuple[str, ...]


@dataclass(frozen=True)
class Describe:
    """What a footprint says of its part, set whole on every change: its
    reference and value, its fields (hidden, as KiCad's own Update PCB has
    them), the schematic symbol it is (path "" leaves that as it is), its
    exclusions, each pad's net by pad number (a pad not named is on none),
    whether it keeps its 3D models, and the pads, by number, a pour joins
    whole whatever the zone says (a pad not named is left as it is)."""

    ref: str
    value: str
    fields: tuple[tuple[str, str], ...]
    path: str
    sheet: str
    sheet_file: str
    dnp: bool
    out_of_bom: bool
    out_of_pos: bool
    pads: tuple[tuple[str, str], ...]
    no_model: bool
    solid: tuple[str, ...] = ()


@dataclass(frozen=True)
class Place:
    """Where a footprint sits: its anchor, its rotation in degrees, and
    whether it is flipped to the back."""

    x: int
    y: int
    rotation: float
    back: bool


@dataclass(frozen=True)
class AddFootprint:
    """Load a footprint from its library file and put it on the board.

    A new part goes to `at` until `place` or a Park moves it. One that
    `replaces` a footprint on the board takes that one's place, side,
    lock, symbol and reference label first, and the old one is removed
    once every other edit is made."""

    footprint: str  # "library:name"
    lib_dir: str  # the library's .pretty folder
    describe: Describe
    at: tuple[int, int] = (0, 0)
    place: Place | None = None
    replaces: str = ""


@dataclass(frozen=True)
class UpdateFootprint:
    """Describe a footprint on the board afresh, and place it when told."""

    uuid: str
    describe: Describe
    place: Place | None = None


@dataclass(frozen=True)
class Park:
    """Lay footprints added in this apply, named by reference, in rows
    below the board's edges, each clear of the last by its own extent as
    KiCad measures it without text; below `origin` on a board with no
    edges yet."""

    refs: tuple[str, ...]
    origin: tuple[int, int]


@dataclass(frozen=True)
class AddShape:
    """A drawing on one layer: a line (start, end), a circle (centre, a
    point on it) or an arc (start, a point between, end)."""

    layer: str
    kind: str
    points: tuple[tuple[int, int], ...]
    width: int


@dataclass(frozen=True)
class AddZone:
    """A zone kforge names and redraws: copper on a net over `points`, or a
    rule area forbidding what `forbid` names ("tracks", "vias", "pads",
    "zones", "footprints")."""

    name: str
    layers: tuple[str, ...]
    points: tuple[tuple[int, int], ...]
    net: str = ""
    priority: int = 0
    full_pads: bool = False  # pads joined whole, not by thermal spokes
    clearance: int = 0
    min_width: int = 0  # the narrowest strip the fill keeps
    thermal_gap: int = 0
    spoke: int = 0
    rule_area: bool = False
    forbid: tuple[str, ...] = ()


@dataclass(frozen=True)
class AddTrack:
    """A straight track from start to end on one copper layer and net;
    locked, the router keeps it and unroute leaves it."""

    start: tuple[int, int]
    end: tuple[int, int]
    width: int
    layer: str
    net: str
    locked: bool = False


@dataclass(frozen=True)
class SetTrack:
    """Give the straight track with this uuid these ends and this width.
    It must be on the board."""

    uuid: str
    start: tuple[int, int]
    end: tuple[int, int]
    width: int


@dataclass(frozen=True)
class SetVia:
    """Put the via with this uuid at `at` and give it this ring width and
    drill, on every layer; the rest of it (net, layers, padstack mode,
    tenting) stays. It must be on the board."""

    uuid: str
    at: tuple[int, int]
    width: int
    drill: int


@dataclass(frozen=True)
class AddVia:
    """A via of `net` at `at`, `width` across its ring and `drill` across
    its hole, with the same ring on every copper layer it spans; locked as
    AddTrack is. A through via, or with two `layers` next to each other in
    the stack, a laser microvia between them."""

    at: tuple[int, int]
    width: int
    drill: int
    net: str
    locked: bool = False
    layers: tuple[str, ...] = ()


@dataclass(frozen=True)
class SetLabel:
    """Show a footprint's reference label on `layer`, centred on (x, y),
    turned `angle` degrees on the board, `height` high and as wide, drawn
    with strokes `thickness` wide. Everything else about it (its font,
    whether it is mirrored) stays as it is."""

    uuid: str
    layer: str
    x: int
    y: int
    angle: float
    height: int
    thickness: int


Edit = (
    Remove | Lock | NewBoard | SetOrigin | SetLayerType | EnableLayers | AddNets
    | AddFootprint | UpdateFootprint | Park | AddShape | AddZone | AddTrack
    | SetTrack | SetVia | AddVia | SetLabel
)  # fmt: skip

_OPS: dict[type, str] = {
    Remove: "remove", Lock: "lock", NewBoard: "new_board",
    SetOrigin: "set_origin", SetLayerType: "set_layer_type",
    EnableLayers: "enable_layers",
    AddNets: "add_nets", AddFootprint: "add_footprint",
    UpdateFootprint: "update_footprint", Park: "park", AddShape: "add_shape",
    AddZone: "add_zone", AddTrack: "add_track", SetTrack: "set_track",
    SetVia: "set_via", AddVia: "add_via",
    SetLabel: "set_label",
}  # fmt: skip


def to_json(edits: Sequence[Edit]) -> list[dict]:
    """The edits as the backend reads them: each a dict with its "op"."""
    return [{"op": _OPS[type(e)], **_lists(asdict(e))} for e in edits]


def _lists(value):
    """Tuples as JSON lists, all the way down, so an edit compares equal to
    itself read back."""
    if isinstance(value, dict):
        return {k: _lists(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_lists(v) for v in value]
    return value


@dataclass(frozen=True)
class Routed:
    """One track, arc or via on the board, as an edit names it."""

    uuid: str
    kind: str  # "segment", "arc" or "via"
    net: str  # "" when on no net, as pcbnew's GetNetname() gives it
    locked: bool
    # In nanometres, as KiCad counts: a via's centre, a track's two ends.
    at: tuple[int, int] | None = None
    ends: tuple[int, int, int, int] | None = None


def _nm(node: Node | None) -> tuple[int, int] | None:
    if node is None or len(node.atoms()) < 2:
        return None
    return round(float(node.atom(0)) * 1e6), round(float(node.atom(1)) * 1e6)


def routed_items(pcb: Path) -> list[Routed]:
    """Every track, arc and via on the board, in file order."""
    root = parse_file(Path(pcb))
    names = _net_names(root)
    out = []
    for item in root.items:
        if not isinstance(item, Node) or item.head not in ("segment", "arc", "via"):
            continue
        uuid = item.first("uuid")
        lock = item.first("locked")
        start, end = _nm(item.first("start")), _nm(item.first("end"))
        out.append(
            Routed(
                uuid=uuid.atom() if uuid is not None and uuid.atoms() else "",
                kind=item.head,
                net=_net(item.first("net"), names) or "",
                # (locked yes) in KiCad 10; a bare `locked` atom in older files.
                locked=(lock is not None and lock.atoms() == ["yes"])
                or "locked" in item.atoms(),
                at=_nm(item.first("at")) if item.head == "via" else None,
                ends=(*start, *end) if start and end else None,
            )
        )
    return out
