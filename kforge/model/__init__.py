"""Shared design model: the dataclasses every schematic/PCB reader and gate
in kicad-forge consumes. Frozen where identity is by value (Land, Part, Net,
Stackup); Design itself is mutable so loaders can build it up incrementally.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError


@dataclass(frozen=True)
class PadDrawing:
    """One shape a custom pad draws round its anchor: a line of points in
    millimetres in the pad's own frame (y down, before the pad's angle), a
    closed shape repeating its first, a curve flattened."""

    points: tuple[tuple[float, float], ...]
    width_mm: float = 0.0  # the stroke's width; 0.0 for a bare filled shape
    filled: bool = False


@dataclass(frozen=True)
class Land:
    number: str
    x_mm: float
    y_mm: float
    size_x_mm: float
    size_y_mm: float
    shape: str
    pad_type: str = ""  # "smd" | "thru_hole" | "np_thru_hole" | "connect"
    drill_mm: float = 0.0
    net: str | None = None
    layers: tuple[str, ...] = ()  # as the pad lists them: "F.Cu", "*.Cu", ...
    # The pad's angle as a board file stores it: its footprint's placement
    # angle plus its own turn within the footprint.
    rotation_deg: float = 0.0
    # A roundrect's corner radius over its shorter side; 0.0 for any other
    # shape or when the file gives none.
    roundrect_rratio: float = 0.0
    # KiCad's "heatsink pad" property: how a footprint marks its exposed or
    # thermal pad.
    heatsink: bool = False
    # The pad's own clearance, (clearance ...) in the pad; 0.0 when it asks
    # for none and takes its net class's.
    clearance_mm: float = 0.0
    # The name the board's symbol gives this pad's pin, (pinfunction ...)
    # in the pad: "K" and "A" on an LED. Empty when the symbol names none.
    pin_function: str = ""
    # The pad's own solder mask expansion, (solder_mask_margin ...) in the
    # pad; None when it sets none and takes its footprint's or the board's.
    mask_margin_mm: float | None = None
    # What a custom pad draws besides its anchor, which size_x_mm and
    # size_y_mm give; empty for any other shape. Most of such a pad's copper
    # can be here: an antenna's strip on a 0.2 mm anchor.
    drawn: tuple[PadDrawing, ...] = ()


@dataclass(frozen=True)
class Model3d:
    """A footprint's 3D model reference, as the board file states it."""

    path: str
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    # Where the model sits against the footprint's origin, in millimetres,
    # z up from the side the part is on.
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0)


@dataclass(frozen=True)
class Part:
    ref: str
    value: str | None = None
    mpn: str | None = None
    lcsc: str | None = None
    manufacturer: str | None = None
    footprint: str | None = None
    x_mm: float = 0.0  # footprint's own placement, board-absolute
    y_mm: float = 0.0
    rotation_deg: float | None = None
    side: str | None = None  # "F" | "B" | None
    in_bom: bool = True
    exclude_from_pos: bool = False
    dnp: bool = False  # fitted with nothing: kept in KiCad's BOM, never ordered
    locked: bool = False  # KiCad's footprint lock: someone said it stays put
    lands: tuple[Land, ...] = ()
    models: tuple[Model3d, ...] = ()
    # The courtyard drawn on F.CrtYd / B.CrtYd: polylines of footprint-frame
    # points, in the frame the pads are held in (so the same placement turns
    # both into board coordinates). Closed shapes repeat their first point;
    # arcs and circles are already flattened. Empty when none is drawn.
    courtyard: tuple[tuple[tuple[float, float], ...], ...] = ()
    # The centres of the small dots drawn on its silkscreen and fab layers,
    # in the frame its pads are held in: the polarity or pin-1 marks.
    marks: tuple[tuple[float, float], ...] = ()
    # The footprint's solder mask expansion for its pads, (solder_mask_margin
    # ...) in the footprint; None when it sets none and takes the board's.
    mask_margin_mm: float | None = None


@dataclass(frozen=True)
class Via:
    """One `(via ...)`. `kind` is KiCad's via type as the file names it:
    "through" (written as a bare `(via`), "micro", "blind" or "buried". A
    microvia is laser drilled and the rest mechanically, which is why fab
    limits treat them apart. The span is the two copper layers the file
    lists, top first."""

    x_mm: float
    y_mm: float
    drill_mm: float
    kind: str = "through"
    top_layer: str = "F.Cu"
    bottom_layer: str = "B.Cu"
    size_mm: float = 0.0  # the pad's diameter; 0.0 when the file gives none
    net: str | None = None  # by name, as a track's; None when on no net
    # Whether solder mask covers the via on each face, as the via itself
    # says in its (tenting ...); None when it takes the board's setting
    # (Design.tent_front, Design.tent_back).
    tented_front: bool | None = None
    tented_back: bool | None = None

    @property
    def laser(self) -> bool:
        return self.kind == "micro"


@dataclass(frozen=True)
class Track:
    """One copper trace: a straight `(segment ...)`, or a curved `(arc ...)`
    which also carries the point the arc passes through between its ends.
    The arc form is as pcbnew 10.0.3 writes it; no board on hand carried
    one, so it is checked against a file KiCad itself was made to write."""

    start_x_mm: float
    start_y_mm: float
    end_x_mm: float
    end_y_mm: float
    width_mm: float
    layer: str
    net: str | None
    mid_x_mm: float | None = None  # None on a straight track
    mid_y_mm: float | None = None


@dataclass(frozen=True)
class Net:
    name: str
    nodes: tuple[tuple[str, str], ...]  # (ref, pin), sorted
    # (ref, pin, pin name) for the nodes whose symbol names the pin, sorted.
    # Separate from nodes because nodes is the identity every existing gate
    # and the IDEN45 characterisation corpus compare on, and because a
    # passive's pins have no name at all - most nodes have no entry here.
    functions: tuple[tuple[str, str, str], ...] = ()
    # (ref, pin, pin type) as the symbol types the pin: "power_in", "input",
    # "passive" and so on, for the nodes whose netlist states one. A net
    # with a power pin on it is a supply.
    types: tuple[tuple[str, str, str], ...] = ()


@dataclass(frozen=True)
class Stackup:
    copper_layers: tuple[str, ...] = ()
    copper_finish: str | None = None
    copper_thickness_mm: dict[str, float] = field(default_factory=dict)
    board_thickness_mm: float | None = None
    # The dielectric between each pair of neighbouring copper layers, top
    # down, as its plies: one per dielectric layer and one per sublayer.
    gaps: tuple[tuple[Ply, ...], ...] = ()
    # A copper layer given a name of its own in KiCad, by its standard name:
    # {"F.Cu": "Top"}. KiCad's exports, the router's input among them, use
    # the name given.
    layer_names: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Ply:
    """One dielectric sheet of a board's stackup, as the board file states
    it: core or prepreg, its thickness, and its Er when one is given."""

    kind: str
    thickness_mm: float
    epsilon_r: float | None = None


@dataclass(frozen=True)
class EdgeSegment:
    """One straight Edge.Cuts drawing, in board coordinates."""

    x1_mm: float
    y1_mm: float
    x2_mm: float
    y2_mm: float


@dataclass(frozen=True)
class EdgeArc:
    """One curved Edge.Cuts drawing, resolved at parse time from KiCad's
    (start, mid, end) three-point form into the centre/radius/sweep a distance
    query actually needs. A full circle is the special case where the sweep
    covers everything, flagged by full=True."""

    cx_mm: float
    cy_mm: float
    r_mm: float
    start_rad: float
    end_rad: float
    counter_clockwise: bool
    full: bool = False


@dataclass(frozen=True)
class BoardOutline:
    """The Edge.Cuts geometry's bounding box - deliberately not its exact
    polygon. Good enough to catch a part placed entirely off-board (the
    T45 incident this exists for: holes 37-53mm outside); it does not
    claim precision against notches or non-rectangular outlines."""

    min_x_mm: float
    min_y_mm: float
    max_x_mm: float
    max_y_mm: float

    def contains(self, x_mm: float, y_mm: float) -> bool:
        return (
            self.min_x_mm <= x_mm <= self.max_x_mm
            and self.min_y_mm <= y_mm <= self.max_y_mm
        )


@dataclass(frozen=True)
class FilledZone:
    """One disjoint copper-fill island: one `(filled_polygon ...)` block
    from a `.kicad_pcb` zone - a single zone/layer pair can have many.
    `points` is the fracture-encoded boundary KiCad already computed and
    saved; holes (thermal reliefs, other-net clearance) are folded into
    it as a slit-connected single ring, not separate contours. KiCad
    joins each hole to the outer edge by a zero-width slit before it
    saves, so an even-odd ray cast over the one ring gets holes right
    with no special handling. The bbox fields are a
    precomputed query pre-filter, same role as BoardOutline's box."""

    net: str | None  # None for a keepout/rule-area zone
    layer: str
    points: tuple[tuple[float, float], ...]
    min_x_mm: float
    min_y_mm: float
    max_x_mm: float
    max_y_mm: float


@dataclass(frozen=True)
class ZoneOutline:
    """One `(zone ...)` as DECLARED, whether or not anything was ever
    poured into it. FilledZone models the copper that exists; this models
    the copper that was asked for, and the two differ in the case that
    matters most: a zone drawn and never filled plots gerbers with no
    plane copper at all.

    ICARUS's 2026-08-23 field report is why this exists. kforge modelled
    only filled polygons, so four unpoured In1.Cu ground zones read as
    "no zones on this board" - and PCB-ZONEFILL, whose whole job is
    catching a fill that doesn't match the design, went NA on a board a
    pcbnew oracle put 3416.77 mm2 away from a fresh pour.

    `is_filled` is KiCad's OWN filled flag - the `yes` in `(fill yes ...)`,
    written from ZONE::IsFilled(). It is a statement about the file, not
    about anyone's intent: KiCad offers no "leave this copper zone
    unfilled" setting, so a zone with no fill is a zone nobody has poured,
    which is exactly what a fab needs told. Read past that once already:
    the first version of this class called the flag `fill_enabled` and the
    gate skipped every zone without it, which excluded precisely the
    never-poured zones it existed to catch.
    """

    net: str | None  # a net name; empty or absent on a rule area
    layers: tuple[str, ...]  # as declared: (layer ...) or (layers ...)
    is_filled: bool  # KiCad's own (fill yes ...) flag: this zone has fill data
    is_keepout: bool  # a rule area; never poured by design
    filled_layers: frozenset[str]  # layers that actually carry a filled_polygon
    uuid: str  # KiCad's own zone uuid; stable across re-pours, "" pre-KiCad-7
    name: str = ""  # KiCad's zone name; kforge names its own "kforge:..."
    # The outline as drawn, in board millimetres: the first ring is the
    # outline, any after it holes in it, as KiCad reads a zone's polygons.
    outline: tuple[tuple[tuple[float, float], ...], ...] = ()
    # A rule area's not_allowed items (see RuleArea.forbids); empty for a
    # zone that is not one.
    forbids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class RuleArea:
    """A rule area (keep-out), on the board or drawn inside a footprint,
    with its outline in board coordinates (a board file keeps a footprint's
    zones there too), and what it keeps out."""

    ref: str  # the footprint that draws it; "" for the board's own
    layers: tuple[str, ...]  # as declared: "F.Cu", "*.Cu", "F&B.Cu", ...
    points: tuple[tuple[float, float], ...]
    # What it forbids, from its (keepout ...): the names KiCad writes
    # not_allowed for, among tracks, vias, pads, copperpour, footprints.
    forbids: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Graphic:
    """A drawn shape, on the board or inside a footprint. Only what a gate
    needs to know about it: where it is, what kind, whether it is filled,
    and the line it follows."""

    layer: str
    kind: str  # "line" | "arc" | "circle" | "rect" | "poly"
    filled: bool
    ref: str = ""  # the footprint that draws it; "" for the board's own
    # The line its stroke follows, in board millimetres: a closed shape
    # repeats its first point, an arc or circle is flattened to within
    # GRAPHIC_SAGITTA_MM of the curve. Empty when the file gives no points.
    points: tuple[tuple[float, float], ...] = ()
    width_mm: float = 0.0  # the stroke's width


# How far a flattened arc or circle in Graphic.points may sit inside the
# true curve.
GRAPHIC_SAGITTA_MM = 0.0005


@dataclass
class Design:
    source: Path
    kind: str  # "sch" | "pcb" | "netlist"
    parts: dict[str, Part] = field(default_factory=dict)
    nets: dict[str, Net] = field(default_factory=dict)
    rules: dict[str, float] = field(default_factory=dict)
    severities: dict[str, str] = field(default_factory=dict)
    stackup: Stackup = field(default_factory=Stackup)
    outline: BoardOutline | None = None
    # Edge.Cuts as drawn, for distance queries the bounding box cannot answer.
    edge_segments: tuple[EdgeSegment, ...] = ()
    edge_arcs: tuple[EdgeArc, ...] = ()
    vias: tuple[Via, ...] = ()
    via_protection_declared: bool = False
    # The board's via tenting, (setup (tenting ...)): whether solder mask
    # covers a via on each face unless the via says otherwise.
    tent_front: bool = True
    tent_back: bool = True
    # The board's solder mask expansion for pads and vias,
    # (setup (pad_to_mask_clearance ...)).
    mask_expansion_mm: float = 0.0
    zones: tuple[FilledZone, ...] = ()
    # Zones as declared, including ones nothing was ever poured into.
    zone_outlines: tuple[ZoneOutline, ...] = ()
    # Rule areas, the board's and its footprints'.
    rule_areas: tuple[RuleArea, ...] = ()
    tracks: tuple[Track, ...] = ()
    graphics: tuple[Graphic, ...] = ()


# Property-name aliases, shared by sch and pcb loaders.
LCSC_KEYS = ("LCSC", "JLCPCB", "JLCPCB Part", "LCSC Part #")
MPN_KEYS = ("MPN", "Mfr_PN", "MFR_PN", "Manufacturer_Part_Number")
MANUFACTURER_KEYS = ("Manufacturer", "MFR", "Mfr", "Manufacturer_Name")


_LCSC = re.compile(r"C\d+")


def lcsc_number(value: str | None, where: str) -> str | None:
    """An LCSC part number as a board or schematic field holds it, or None
    for an empty field ("~" is KiCad's old way of writing one).

    Anything else is refused, here at the door. The number goes on to be a
    file name in the facts store, part of a URL, and a word in commands
    kforge prints for someone to paste; a board file is other people's data.
    """
    text = (value or "").strip()
    if text in ("", "~"):
        return None
    if not _LCSC.fullmatch(text):
        raise ForgeError(
            f"{where}: {text!r} is not an LCSC part number (C followed by "
            "digits, such as C25804)"
        )
    return text


def pick(props: dict[str, str], keys: tuple[str, ...]) -> str | None:
    for k in keys:
        v = props.get(k, "").strip()
        if v:
            return v
    return None


def library_basename(name: str | None) -> str:
    """The part after a KiCad `Library:Name` id's last colon, or the whole
    string when there is no library prefix. Shared so "strip the library
    prefix" has one definition instead of drifting per gate."""
    if not name:
        return ""
    return name.rsplit(":", 1)[-1]


def same_land(a: str | None, b: str | None) -> bool:
    """Do two footprint ids name the same land? The footprint's own name is
    the land; the library in front of it is whatever the repo filed it
    under. A rotation fact measured on "TDFN-8" holds for a board that keeps
    that footprint as "myproject:TDFN-8", and a shipped fact carries no
    repo's library name at all."""
    return library_basename(a) == library_basename(b)
