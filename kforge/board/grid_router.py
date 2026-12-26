"""board route --engine grid: a negotiated-congestion grid router for small,
dense boards.

Freerouting is kforge's router, and stays the default. On a small board
crowded with fixed copper it can fail outright: one watch board's LED
matrix, 20,000 fixed segments and 634 pads, took Freerouting 40 minutes a
pass and connected nothing. This router was grown on that board (the
ICARUS rev-a2 router) and proven on three of its boards before it came
here. It does no more than a small board needs:

  * Each copper layer the board routes on is rasterised at `pitch_mm`
    (0.025 mm by default). A cell is blocked for a net when another net's
    copper, a hole, the board edge or a rule area is within the clearance
    the board's rules ask, plus the half width of what is being routed.
  * Each net is routed as a tree by A*, its pieces (clusters of copper
    already joined, as kforge.board.connectivity reads them) joined
    nearest first. Pads, existing vias and existing tracks of the net are
    its terminals. A layer change is a new through via, or a laser
    microvia between two layers next to each other where the settings
    allow one and it is no dearer.
  * Nets negotiate (PathFinder): routed copper does not block, it costs,
    by how many other nets are within reach of a cell, at a present-cost
    weight that grows every pass, on top of a history cost that grows
    wherever two nets fought. Nets in conflict are ripped up and routed
    again; when that stalls, every net is.
  * When a handful of conflicts is left, the endgame rips up those nets and
    their neighbours and routes them again with other nets' copper
    blocking outright, in several orders, until one fits.
  * Wide nets neck to a narrower width near their own pads, so they can
    enter fine-pitch lands.
  * RF nets, named in the settings, route first, on a board with no other
    routed copper, and are then fixed, with a guard band kept clear on the
    layers next to them. Layers can be kept for the nets with a pad there.

The grid answers clearances conservatively: every clearance radius is
rounded up by a whole cell, so a straight track drawn between cell centres
never comes closer than the rule, and a new via keeps hole-to-hole spacing
from every drilled hole, its own net's included. The grid takes the net
classes and the board minimums of the project file; custom .kicad_dru
rules it does not read. KiCad's DRC (the layout gates) has the last word.

It is for small boards only: its planes are whole-board rasters, so it
refuses a grid of more than MAX_CELLS cells. One net's search keeps its
state in flat arrays over a window round the connection it makes, grown
when no path fits, not over the board. Pure Python, no numpy.
"""

from __future__ import annotations

import heapq
import math
from array import array
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from kforge import ForgeError
from kforge.board.clearance import (
    MASK_NM,
    Arc,
    Area,
    Circle,
    Copper,
    Item,
    Poly,
    Rect,
    Seg,
    Shape,
)
from kforge.board.connectivity import clusters
from kforge.model.from_pcb import _gaps, load_pcb
from kforge.model.pads import exposed_pads

PITCH_MM = 0.025
# The most cells the grid may have: a 50 x 50 mm board at 0.025 mm. Every
# plane is a whole-board raster, one per layer and swept radius.
MAX_CELLS = 2001 * 2001
BUDGET = "a 50 x 50 mm board at 0.025 mm"

SLACK_MM = 0.001  # added to every keep-out radius, against float rounding
TURN = 0.2  # the cost of a bend, in cells
PRESENT_START, PRESENT_GROWTH, PRESENT_MAX = 0.3, 1.5, 200.0
ENDGAME_MAX = 16  # the endgame takes over at this many nets in conflict
ENDGAME_FROM, ENDGAME_EVERY = 20, 5  # from this pass, every so many passes
NEAR_MM, WIDE_MM = 3.0, 12.0  # search windows around a connection, tried in turn

NO_NET = 0xFFFF  # a hard plane cell blocked for every net
_INC = bytes(range(1, 256)) + b"\xff"
_DEC = b"\x00" + bytes(range(255))
_SQRT2 = math.sqrt(2)
_STEPS = (
    (-1, 0, 1.0, 0), (1, 0, 1.0, 1), (0, -1, 1.0, 2), (0, 1, 1.0, 3),
    (-1, -1, _SQRT2, 4), (-1, 1, _SQRT2, 5), (1, -1, _SQRT2, 6), (1, 1, _SQRT2, 7),
)  # fmt: skip

# --- configuration -------------------------------------------------------------

TABLE = "grid_route"
WHERE = f"kforge.toml [board.{TABLE}]"


@dataclass(frozen=True)
class KeepClear:
    """A part other nets may not route under, on these layers: its
    courtyard's box. Its own nets may, and those in `allow`."""

    ref: str
    layers: tuple[str, ...]
    allow: tuple[str, ...] = ()


@dataclass(frozen=True)
class Microvias:
    """Laser microvias, each between two copper layers next to each other
    in the stack. Sizes in mm; None takes the net class's microvia."""

    layers: tuple[tuple[str, str], ...]
    width_mm: float | None = None
    drill_mm: float | None = None
    cost: float = 12.0  # a layer change by microvia, in cells


@dataclass(frozen=True)
class RfNets:
    """Nets routed first, on a board with no other routed copper yet, then
    frozen as obstacles. Each gets a guard band on the copper layers next
    to its tracks' layer: `guard_mm` past each edge of the track, kept
    clear of every net but `guard_net` (the plane's, if any)."""

    nets: tuple[str, ...]
    guard_mm: float = 0.0
    guard_net: str = ""


@dataclass(frozen=True)
class GridConfig:
    """How the grid router routes one board ([board.grid_route])."""

    pitch_mm: float = PITCH_MM
    # The layers it routes on; () for every copper layer.
    layers: tuple[str, ...] = ()
    # A layer's cost per cell, against 1.0: a dear layer is used less.
    layer_cost: dict[str, float] = field(default_factory=dict)
    via_cost: float = 30.0  # a layer change, in cells
    passes: int = 80
    history_step: float = 0.5  # history added per pass where nets fought
    neck_mm: float = 0.7  # how far from its own pads a wide net necks
    # The width a wide net necks to; None for the Default class's width.
    neck_width_mm: float | None = None
    # Nets held to some layers only, such as a switch node on its own side.
    net_layers: dict[str, tuple[str, ...]] = field(default_factory=dict)
    no_vias: tuple[str, ...] = ()  # nets that may not change layer
    keep_clear: tuple[KeepClear, ...] = ()
    # Parts whose pads a via of the pad's own net may land in (a board whose
    # house fills and caps via-in-pad).
    via_in_pad: tuple[str, ...] = ()
    microvias: Microvias | None = None
    rf: RfNets | None = None
    # Layers a net may use only if it has a pad there (a watch face's F.Cu).
    only_nets_with_pads_on: tuple[str, ...] = ()


_KEYS = {
    "pitch_mm", "layers", "layer_cost", "via_cost", "passes", "history_step",
    "neck_mm", "neck_width_mm", "net_layers", "no_vias", "keep_clear",
    "via_in_pad", "microvias", "rf", "only_nets_with_pads_on",
}  # fmt: skip


def _num(table: dict, key: str, default: float, low: float = 0.0) -> float:
    value = table.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ForgeError(f"{WHERE}: {key} must be a number")
    if value <= low:
        raise ForgeError(f"{WHERE}: {key} must be more than {low:g}")
    return float(value)


def _neck_mm(table: dict) -> float:
    value = table.get("neck_mm", 0.7)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ForgeError(f"{WHERE}: neck_mm must be a number, 0 (no necking) or more")
    return float(value)


def _names(value: object, what: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ForgeError(f'{WHERE}: {what} must be a list of names, like ["F.Cu"]')
    return tuple(value)


def _microvias(value: object) -> Microvias | None:
    if value is None:
        return None
    usage = (
        f'{WHERE}: write microvias as {{ layers = [["B.Cu", "In2.Cu"]], '
        "width_mm = 0.3, drill_mm = 0.1, cost = 12 }} (all but layers optional)"
    )
    if not isinstance(value, dict) or set(value) - {
        "layers", "width_mm", "drill_mm", "cost"
    }:  # fmt: skip
        raise ForgeError(usage)
    pairs = value.get("layers")
    if (
        not isinstance(pairs, list)
        or not pairs
        or not all(
            isinstance(p, list) and len(p) == 2 and p[0] != p[1]
            and all(isinstance(n, str) and n for n in p)
            for p in pairs
        )
    ):  # fmt: skip
        raise ForgeError(usage)
    width = None if "width_mm" not in value else _num(value, "width_mm", 0.0)
    drill = None if "drill_mm" not in value else _num(value, "drill_mm", 0.0)
    if width is not None and drill is not None and drill >= width:
        raise ForgeError(f"{WHERE}: microvias drill_mm must be less than width_mm")
    return Microvias(
        layers=tuple((p[0], p[1]) for p in pairs),
        width_mm=width,
        drill_mm=drill,
        cost=_num(value, "cost", 12.0),
    )


def _rf(value: object) -> RfNets | None:
    if value is None:
        return None
    if (
        not isinstance(value, dict)
        or set(value) - {"nets", "guard_mm", "guard_net"}
        or "nets" not in value
    ):
        raise ForgeError(
            f'{WHERE}: write rf as {{ nets = ["RF_50"], guard_mm = 0.4, '
            'guard_net = "GND" }} (guard_mm and guard_net optional)'
        )
    nets = _names(value["nets"], "rf nets")
    if not nets:
        raise ForgeError(f"{WHERE}: rf nets names no net")
    guard = value.get("guard_mm", 0.0)
    if isinstance(guard, bool) or not isinstance(guard, (int, float)) or guard < 0:
        raise ForgeError(f"{WHERE}: rf guard_mm must be a number, 0 (none) or more")
    guard_net = value.get("guard_net", "")
    if not isinstance(guard_net, str):
        raise ForgeError(f"{WHERE}: rf guard_net must be a net's name")
    return RfNets(nets, float(guard), guard_net)


def grid_config(table: object) -> GridConfig:
    """The [board.grid_route] table, checked. Every key is optional."""
    if table is None:
        return GridConfig()
    if not isinstance(table, dict):
        raise ForgeError(f"{WHERE} must be a table")
    unknown = sorted(set(table) - _KEYS)
    if unknown:
        raise ForgeError(
            f"{WHERE}: no setting {', '.join(unknown)} (settings: "
            f"{', '.join(sorted(_KEYS))})"
        )
    costs = table.get("layer_cost", {})
    if not isinstance(costs, dict):
        raise ForgeError(f'{WHERE}: layer_cost is a table, like {{ "B.Cu" = 1.5 }}')
    layer_cost = {str(k): _num(costs, k, 1.0) for k in costs}
    held = table.get("net_layers", {})
    if not isinstance(held, dict):
        raise ForgeError(f'{WHERE}: net_layers is a table, like {{ SW = ["F.Cu"] }}')
    net_layers = {str(k): _names(v, f"net_layers.{k}") for k, v in held.items()}
    keep = []
    for entry in table.get("keep_clear", []):
        if (
            not isinstance(entry, dict)
            or set(entry) - {"ref", "layers", "allow"}
            or not isinstance(entry.get("ref"), str)
        ):
            raise ForgeError(
                f'{WHERE}: write each keep_clear as {{ ref = "Y1", layers = '
                '["F.Cu"], allow = ["GND"] }} (allow is optional)'
            )
        keep.append(
            KeepClear(
                entry["ref"],
                _names(entry.get("layers"), "keep_clear layers"),
                _names(entry.get("allow", []), "keep_clear allow"),
            )
        )
    passes = table.get("passes", 80)
    if isinstance(passes, bool) or not isinstance(passes, int) or passes < 1:
        raise ForgeError(f"{WHERE}: passes must be a whole number, 1 or more")
    neck_width = table.get("neck_width_mm")
    return GridConfig(
        pitch_mm=_num(table, "pitch_mm", PITCH_MM),
        layers=_names(table["layers"], "layers") if "layers" in table else (),
        layer_cost=layer_cost,
        via_cost=_num(table, "via_cost", 30.0),
        passes=passes,
        history_step=_num(table, "history_step", 0.5),
        neck_mm=_neck_mm(table),
        neck_width_mm=None if neck_width is None else _num(table, "neck_width_mm", 0.0),
        net_layers=net_layers,
        no_vias=_names(table.get("no_vias", []), "no_vias"),
        keep_clear=tuple(keep),
        via_in_pad=_names(table.get("via_in_pad", []), "via_in_pad"),
        microvias=_microvias(table.get("microvias")),
        rf=_rf(table.get("rf")),
        only_nets_with_pads_on=_names(
            table.get("only_nets_with_pads_on", []), "only_nets_with_pads_on"
        ),
    )


# --- the result ----------------------------------------------------------------


@dataclass(frozen=True)
class GridTrack:
    """One straight track, in nanometres."""

    start: tuple[int, int]
    end: tuple[int, int]
    width: int
    layer: str
    net: str


@dataclass(frozen=True)
class GridVia:
    """One new via, in nanometres: through, or a microvia between the two
    `layers` it names."""

    at: tuple[int, int]
    width: int
    drill: int
    net: str
    layers: tuple[str, ...] = ()


@dataclass
class GridPlan:
    tracks: list[GridTrack] = field(default_factory=list)
    vias: list[GridVia] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    # Nets left unrouted, each with why.
    unrouted: dict[str, str] = field(default_factory=dict)
    routed: list[str] = field(default_factory=list)


class _Failure(Exception):
    pass


# --- geometry: the cells within reach of a shape, row by row --------------------

# A shape as rings (filled, even-odd) and capsules (a segment with a
# radius), in mm.
Ring = list[tuple[float, float]]
Capsule = tuple[float, float, float, float, float]


def _mm(p: tuple[int, int]) -> tuple[float, float]:
    return p[0] / 1e6, p[1] / 1e6


def _chords(arc: Arc, tol: float) -> tuple[list[tuple[float, float]], float]:
    """An arc as a polyline in mm, and how far the chords stray from it."""
    cx, cy = _mm(arc.centre)
    sx, sy = _mm(arc.start)
    r = math.hypot(sx - cx, sy - cy)
    a0 = math.atan2(sy - cy, sx - cx)
    if arc.start == arc.end:
        sweep = 2 * math.pi
    else:
        mx, my = _mm(arc.mid)
        ex, ey = _mm(arc.end)
        a1 = (math.atan2(my - cy, mx - cx) - a0) % (2 * math.pi)
        a2 = (math.atan2(ey - cy, ex - cx) - a0) % (2 * math.pi)
        sweep = a2 if a1 <= a2 else a2 - 2 * math.pi
    step = 2 * math.acos(max(-1.0, 1 - tol / r)) if r > tol else math.pi / 2
    n = max(2, math.ceil(abs(sweep) / max(step, 1e-6)))
    pts = [
        (cx + r * math.cos(a0 + sweep * k / n), cy + r * math.sin(a0 + sweep * k / n))
        for k in range(n + 1)
    ]
    sag = r * (1 - math.cos(abs(sweep) / n / 2))
    return pts, sag


def _pieces(shape: Shape, tol: float) -> tuple[list[Ring], list[Capsule]]:
    """A kforge.board.clearance shape as filled rings and capsules, in mm."""
    if isinstance(shape, Seg):
        (ax, ay), (bx, by) = _mm(shape.a), _mm(shape.b)
        return [], [(ax, ay, bx, by, shape.width / 2e6)]
    if isinstance(shape, Circle):
        cx, cy = _mm(shape.c)
        return [], [(cx, cy, cx, cy, shape.r / 1e6)]
    if isinstance(shape, Rect):
        x, y, w, h = (v / 1e6 for v in (shape.x, shape.y, shape.w, shape.h))
        rings = [[(x, y), (x + w, y), (x + w, y + h), (x, y + h)]]
    elif isinstance(shape, Poly):
        rings = [[_mm(p) for p in shape.pts]]
    elif isinstance(shape, Area):
        rings = [[_mm(p) for p in ring] for poly in shape.polys for ring in poly]
    else:
        pts, sag = _chords(shape, tol)
        half = shape.width / 2e6 + sag
        return [], [(a[0], a[1], b[0], b[1], half) for a, b in pairwise(pts)]
    caps = [
        (r[k][0], r[k][1], r[(k + 1) % len(r)][0], r[(k + 1) % len(r)][1], 0.0)
        for r in rings
        for k in range(len(r))
    ]
    return rings, caps


class _Grid:
    """The cells: x0, y0 the centre of cell (0, 0), in mm, pitch p apart."""

    def __init__(self, x0: float, y0: float, w: int, h: int, p: float):
        self.x0, self.y0, self.w, self.h, self.p = x0, y0, w, h, p
        self.n = w * h

    def ij(self, x: float, y: float) -> tuple[int, int]:
        i = min(max(round((y - self.y0) / self.p), 0), self.h - 1)
        j = min(max(round((x - self.x0) / self.p), 0), self.w - 1)
        return i, j

    def cell(self, x: float, y: float) -> int:
        i, j = self.ij(x, y)
        return i * self.w + j

    def xy(self, c: int) -> tuple[float, float]:
        i, j = divmod(c, self.w)
        return self.x0 + j * self.p, self.y0 + i * self.p

    def _cols(self, lo: float, hi: float) -> tuple[int, int]:
        j0 = max(math.ceil((lo - self.x0) / self.p - 1e-9), 0)
        j1 = min(math.floor((hi - self.x0) / self.p + 1e-9), self.w - 1)
        return j0, j1

    def _rows(self, lo: float, hi: float) -> range:
        i0 = max(math.ceil((lo - self.y0) / self.p - 1e-9), 0)
        i1 = min(math.floor((hi - self.y0) / self.p + 1e-9), self.h - 1)
        return range(i0, i1 + 1)

    def capsule(self, cap: Capsule) -> Iterator[tuple[int, int, int]]:
        """(row, first, last column) of the cells whose centre is within r
        of the segment: a capsule is convex, so each row is one span, the
        hull of the two end disks' and the swept band's."""
        ax, ay, bx, by, r = cap
        dx, dy = bx - ax, by - ay
        length = math.hypot(dx, dy)
        band = []
        if length > 0:
            nx, ny = -dy / length * r, dx / length * r
            band = [(ax + nx, ay + ny), (bx + nx, by + ny),
                    (bx - nx, by - ny), (ax - nx, ay - ny)]  # fmt: skip
        for i in self._rows(min(ay, by) - r, max(ay, by) + r):
            y = self.y0 + i * self.p
            lo, hi = math.inf, -math.inf
            for cx, cy in ((ax, ay), (bx, by)):
                d = y - cy
                if abs(d) <= r:
                    s = math.sqrt(r * r - d * d)
                    lo, hi = min(lo, cx - s), max(hi, cx + s)
            for k in range(len(band)):
                (x1, y1), (x2, y2) = band[k], band[(k + 1) % 4]
                if y1 != y2 and (y1 - y) * (y2 - y) <= 0:
                    x = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
                    lo, hi = min(lo, x), max(hi, x)
            if lo <= hi:
                j0, j1 = self._cols(lo, hi)
                if j0 <= j1:
                    yield i, j0, j1

    def fill(self, rings: Sequence[Ring]) -> Iterator[tuple[int, int, int]]:
        """(row, first, last column) of the cells whose centre is inside
        the rings, even-odd."""
        ys = [p[1] for r in rings for p in r]
        if not ys:
            return
        edges = [(r[k], r[(k + 1) % len(r)]) for r in rings for k in range(len(r))]
        for i in self._rows(min(ys), max(ys)):
            y = self.y0 + i * self.p
            xs = sorted(
                x1 + (y - y1) * (x2 - x1) / (y2 - y1)
                for (x1, y1), (x2, y2) in edges
                if (y1 > y) != (y2 > y)
            )
            for a, b in zip(xs[::2], xs[1::2], strict=False):
                j0 = max(math.ceil((a - self.x0) / self.p), 0)
                j1 = min(math.floor((b - self.x0) / self.p), self.w - 1)
                if j0 <= j1:
                    yield i, j0, j1

    def grown(
        self, rings: Sequence[Ring], caps: Sequence[Capsule], keep: float
    ) -> Iterator[tuple[int, int, int]]:
        """The cells within keep of a shape given as rings and capsules."""
        yield from self.fill(rings)
        for ax, ay, bx, by, r in caps:
            yield from self.capsule((ax, ay, bx, by, r + keep))

    def runs(self, spans: Iterator[tuple[int, int, int]]) -> list[tuple[int, int]]:
        """Spans merged row by row into flat (start, end) runs, end open."""
        rows: dict[int, list[tuple[int, int]]] = {}
        for i, j0, j1 in spans:
            rows.setdefault(i, []).append((j0, j1))
        out = []
        for i in sorted(rows):
            base = i * self.w
            segs = sorted(rows[i])
            s, e = segs[0]
            for a, b in segs[1:]:
                if a <= e + 1:
                    e = max(e, b)
                else:
                    out.append((base + s, base + e + 1))
                    s, e = a, b
            out.append((base + s, base + e + 1))
        return out


class _Plane:
    """One layer at one swept radius. `hard` holds fixed copper: 0 free, a
    net's id where only that net's copper is in reach, NO_NET where any
    other or no net's is. `soft` counts the nets whose routed copper is in
    reach: it costs, it does not block (negotiation)."""

    __slots__ = ("hard", "own", "soft")

    def __init__(self, n: int):
        self.hard = array("H", bytes(2 * n))
        self.soft = bytearray(n)
        self.own: dict[str, list[tuple[int, int]]] = {}

    def stamp(self, runs: list[tuple[int, int]], owner: int) -> None:
        hard = self.hard
        for s, e in runs:
            if set(hard[s:e]) <= {0, owner}:
                hard[s:e] = array("H", [owner]) * (e - s)
                continue
            for c in range(s, e):
                v = hard[c]
                if v != owner:
                    hard[c] = owner if v == 0 else NO_NET

    def add(self, net: str, runs: list[tuple[int, int]]) -> None:
        soft = self.soft
        for s, e in runs:
            chunk = soft[s:e]
            if chunk.find(255) >= 0:
                raise ForgeError("grid router: over 254 nets in reach of one cell")
            soft[s:e] = chunk.translate(_INC)
        self.own[net] = runs

    def remove(self, net: str) -> None:
        soft = self.soft
        for s, e in self.own.pop(net, ()):
            soft[s:e] = soft[s:e].translate(_DEC)


def _fill_runs(arr: bytearray, runs: list[tuple[int, int]]) -> None:
    for s, e in runs:
        arr[s:e] = b"\x01" * (e - s)


# --- the board as the router sees it ---------------------------------------------


@dataclass
class _Net:
    """A net to route and the rules it routes by, in mm (widths in nm too)."""

    name: str
    nid: int
    width_nm: int
    neck_nm: int | None
    via_nm: tuple[int, int]
    clear: float
    layers: list[int]  # indexes into the router's routing layers
    vias: bool
    pieces: list[list[tuple[int, int, str]]]  # each cluster: (state..)
    snap: dict[int, tuple[int, int]]  # terminal state -> exact point, nm
    names: list[str]  # each cluster's name for a message
    points: list[list[tuple[float, float]]]  # each cluster's points, mm
    r_wide: float = 0.0
    r_neck: float = 0.0
    r_via: float = 0.0
    neck_cells: set[int] = field(default_factory=set)
    # The microvias it may use: (layer index, layer index) into `layers`,
    # each pair's names, and their size in nm and swept radius.
    micro: list[tuple[int, int, tuple[str, str]]] = field(default_factory=list)
    micro_nm: tuple[int, int] = (0, 0)
    r_micro: float = 0.0

    @property
    def width(self) -> float:
        return self.width_nm / 1e6

    @property
    def via_w(self) -> float:
        return self.via_nm[0] / 1e6

    @property
    def via_d(self) -> float:
        return self.via_nm[1] / 1e6

    def via_size(self, span: tuple[str, ...]) -> tuple[float, float]:
        """A via's ring and drill in mm: a through via's, or a microvia's."""
        nm = self.micro_nm if span else self.via_nm
        return nm[0] / 1e6, nm[1] / 1e6


# A routed via: x, y in mm and the layers a microvia spans, () for through.
_Via = tuple[float, float, tuple[str, ...]]


@dataclass
class _Route:
    """A net's routed copper: tracks as (layer, width nm, points mm) and
    vias."""

    tracks: list[tuple[str, int, list[tuple[float, float]]]]
    vias: list[_Via]


def _key(r: float) -> float:
    return round(r, 6)


class _Router:
    def __init__(
        self,
        copper: Copper,
        config: GridConfig,
        nets: Sequence[str] | None,
        progress: Callable[[str], None] | None = None,
    ):
        self.copper = copper
        self.config = config
        self.say = progress or (lambda line: None)
        self.log: list[str] = []
        rules = copper.rules
        self.rules = rules
        order = list(copper.board.order)
        self.copper_layers = order
        wanted = list(config.layers) or order
        for lay in [*wanted, *config.layer_cost]:
            if lay not in order:
                raise ForgeError(
                    f"{WHERE}: the board has no copper layer {lay} (it has "
                    f"{', '.join(order)})"
                )
        self.layers = [lay for lay in order if lay in wanted]
        self.base = [config.layer_cost.get(lay, 1.0) for lay in self.layers]
        for lay in config.only_nets_with_pads_on:
            if lay not in order:
                raise ForgeError(
                    f"{WHERE}: only_nets_with_pads_on names {lay}, which the "
                    "board does not have"
                )
        self.pairs = self._pairs()
        self.p = config.pitch_mm
        self.grid = self._grid()
        g = self.grid
        self.min_hole = rules.min_hole / 1e6
        self.h2h = rules.min_hole_to_hole / 1e6
        self.min_edge = rules.min_edge / 1e6
        self.ids: dict[str, int] = {}
        for item in copper.items:
            if item.connected and item.net and item.net not in self.ids:
                self.ids[item.net] = len(self.ids) + 1
        if len(self.ids) >= NO_NET:
            raise ForgeError(f"grid router: {len(self.ids)} nets, more than it holds")
        self.nets = self._nets(nets)
        self.floor = self._clear_floor()
        default_w = rules.track_width("")
        neck = (
            round(config.neck_width_mm * 1e6)
            if config.neck_width_mm is not None
            else default_w
        )
        for net in self.nets.values():
            extra = net.clear - self.floor
            if net.width_nm > neck and config.neck_mm > 0:
                net.neck_nm = neck
            net.r_wide = _key(net.width / 2 + extra)
            net.r_neck = _key(
                (net.neck_nm if net.neck_nm else net.width_nm) / 2e6 + extra
            )
            net.r_via = _key(
                max(net.via_w / 2 + extra, net.via_d / 2 + self.min_hole - self.floor)
            )
            if net.micro:
                mw, md = net.via_size(net.micro[0][2])
                net.r_micro = _key(
                    max(mw / 2 + extra, md / 2 + self.min_hole - self.floor)
                )
        narrowest = min(
            [n.neck_nm or n.width_nm for n in self.nets.values()] or [default_w]
        )
        if self.p > narrowest / 2e6:
            raise ForgeError(
                f"{WHERE}: pitch_mm {self.p:g} is more than half the narrowest "
                f"track it would lay ({narrowest / 1e6:g} mm), where a track's "
                "ends could miss the copper they join; make it finer"
            )
        self.track_r = sorted({n.r_wide for n in self.nets.values()}
                              | {n.r_neck for n in self.nets.values()})  # fmt: skip
        self.via_r = sorted({n.r_via for n in self.nets.values()})
        self.track_planes = {
            (lay, r): _Plane(g.n) for lay in self.layers for r in self.track_r
        }
        self.via_planes = {(lay, r): _Plane(g.n) for lay in order for r in self.via_r}
        # A microvia's planes are on its own two layers only.
        for net in self.nets.values():
            for _, _, span in net.micro:
                for lay in span:
                    if (lay, net.r_micro) not in self.via_planes:
                        self.via_planes[(lay, net.r_micro)] = _Plane(g.n)
        self.no_via = bytearray(g.n)
        # Where a microvia may not go for an SMD pad, one raster per pair.
        self.no_micro = {span: bytearray(g.n) for span in self.pairs}
        self.holes = bytearray(g.n)
        self.hist = {lay: array("f", bytes(4 * g.n)) for lay in self.layers}
        sizes = [n.via_nm for n in self.nets.values()] or [rules.via_size("")]
        self.max_via = (max(w for w, _ in sizes), max(d for _, d in sizes))
        self.via_pads = self._via_pads()
        self.keeps = self._keeps()
        self.rf = self._rf_nets()
        self._stamp_board()
        for net in self.nets.values():
            self._neck(net)
        # New vias by bucket, for hole-to-hole between nets: (x, y, drill, net).
        self.bucket = max(1.0, 2 * self.max_via[1] / 1e6 + self.h2h + self.p)
        self.new_vias: dict[tuple[int, int], list[tuple[float, float, float, str]]] = {}
        self.frozen: set[str] = set()

    # --- set-up

    def _via_pads(self) -> frozenset[str]:
        """The pads via_in_pad lets a via of their own net sit in, named as
        the copper names them ("U4:41"): a part's exposed pads, or a pad
        named on its own. Every other SMD pad keeps every via ring clear,
        as PCB-VIAPAD asks of a tented build."""
        if not self.config.via_in_pad:
            return frozenset()
        pads = {i.name for i in self.copper.items if i.kind == "pad"}
        parts = load_pcb(self.copper.pcb).parts
        out = set()
        for name in self.config.via_in_pad:
            ref, _, number = name.partition(":")
            if number:
                if name not in pads:
                    raise ForgeError(
                        f"{WHERE}: via_in_pad names {name}, not on the board"
                    )
                out.add(name)
            elif ref not in parts:
                raise ForgeError(f"{WHERE}: via_in_pad names {ref}, not on the board")
            else:
                exposed = exposed_pads(parts[ref])
                if not exposed:
                    raise ForgeError(
                        f"{WHERE}: via_in_pad names {ref}, which has no exposed "
                        f'pad; name the pad itself, as "{ref}:1"'
                    )
                out.update(f"{ref}:{land.number}" for land in exposed)
        return frozenset(out)

    def _pairs(self) -> list[tuple[str, str]]:
        """The microvia layer pairs, checked: two copper layers next to
        each other in the stack, both routed on; in stack order."""
        mv = self.config.microvias
        if mv is None:
            return []
        order = self.copper_layers
        gaps = _gaps(self.copper.board.root)
        out = []
        for a, b in mv.layers:
            for lay in (a, b):
                if lay not in self.layers:
                    raise ForgeError(
                        f"{WHERE}: microvias layers name {lay}, which the router "
                        f"does not route on ({', '.join(self.layers)})"
                    )
            if abs(order.index(a) - order.index(b)) != 1:
                raise ForgeError(
                    f"{WHERE}: a microvia joins two layers next to each other "
                    f"in the stack; {a} and {b} are not"
                )
            pair = (a, b) if order.index(a) < order.index(b) else (b, a)
            # A laser drills prepreg, not core (KiCad 11's DRC calls a
            # microvia across core microvia_crosses_core), and with no
            # stackup KiCad takes the dielectric for core.
            if not gaps:
                raise ForgeError(
                    f"{WHERE}: microvias need the board's stackup, to know "
                    f"that {pair[0]} and {pair[1]} are parted by prepreg; set "
                    "its dielectrics in Board Setup"
                )
            kinds = {ply.kind for ply in gaps[order.index(pair[0])]}
            if kinds != {"prepreg"}:
                raise ForgeError(
                    f"{WHERE}: a laser microvia crosses prepreg only, and "
                    f"{pair[0]} and {pair[1]} are parted by "
                    f"{' and '.join(sorted(kinds)) or 'nothing the stackup names'}"
                )
            if pair not in out:
                out.append(pair)
        return out

    def _rf_nets(self) -> list[str]:
        """The rf nets to route first, checked against the board."""
        rf = self.config.rf
        if rf is None:
            return []
        for name in [*rf.nets, *([rf.guard_net] if rf.guard_net else [])]:
            if name not in self.ids:
                raise ForgeError(f"{WHERE}: rf names {name}, a net not on the board")
        return [n for n in rf.nets if n in self.nets]

    def _grid(self) -> _Grid:
        outline = self.copper.outline
        if not outline:
            raise ForgeError(
                f"{self.copper.pcb.name} has no outline on Edge.Cuts; the grid "
                "router routes inside it"
            )
        boxes = [s.box() for s in outline]
        x0, y0 = min(b[0] for b in boxes) / 1e6, min(b[1] for b in boxes) / 1e6
        x1, y1 = max(b[2] for b in boxes) / 1e6, max(b[3] for b in boxes) / 1e6
        w = math.floor((x1 - x0) / self.p) + 1
        h = math.floor((y1 - y0) / self.p) + 1
        cells = w * h
        if cells > MAX_CELLS:
            raise ForgeError(
                f"the grid router is for small boards: {self.copper.pcb.name} is "
                f"{x1 - x0:.1f} x {y1 - y0:.1f} mm, {cells:,} cells at "
                f"{self.p:g} mm, over its budget of {MAX_CELLS:,} cells "
                f"({BUDGET}); route it with Freerouting (leave out --engine "
                "grid), or set a coarser pitch_mm"
            )
        return _Grid(x0, y0, w, h, self.p)

    def _clearance(self, item: Item) -> float:
        """The most clearance any rule kforge reads asks of other copper
        from this item's: its class's, its own local one, the minimum."""
        gap = self.rules.netclass(item.net)[1] if item.connected else 0
        for own in (item.local, item.override):
            if own is not None:
                gap = max(gap, own)
        return max(gap, self.rules.min_clearance) / 1e6

    def _clear_floor(self) -> float:
        """The least clearance any obstacle is stamped with: a net that asks
        more sweeps a wider radius by the difference."""
        values = [self._clearance(i) for i in self.copper.items]
        values += [n.clear for n in self.nets.values()]
        values.append(self.rules.min_clearance / 1e6)
        return min(values)

    def _owner(self, item: Item) -> int:
        return self.ids.get(item.net, NO_NET) if item.connected and item.net else NO_NET

    def _nets(self, wanted: Sequence[str] | None) -> dict[str, _Net]:
        """The nets to route: those asked for, or every net whose copper is
        in more than one piece, with their pieces as terminals."""
        copper, rules = self.copper, self.rules
        on_pads = sorted({i.net for i in copper.items if i.kind == "pad" and i.net})
        names = list(wanted) if wanted is not None else on_pads
        found = clusters(copper, names)
        out: dict[str, _Net] = {}
        for name in names:
            pieces = [c for c in found[name] if c.in_ratsnest]
            if len(pieces) < 2:
                continue
            allowed = self.config.net_layers.get(name)
            if allowed:
                for lay in allowed:
                    if lay not in self.copper_layers:
                        raise ForgeError(
                            f"{WHERE}: net_layers.{name} names {lay}, which the "
                            "board does not have"
                        )
            pads_on = {
                lay
                for cluster in pieces
                for i in cluster.items
                if i.kind == "pad"
                for lay in (i.flashes if i.flashes is not None else i.layers)
            }
            layers = [
                k
                for k, lay in enumerate(self.layers)
                if (not allowed or lay in allowed)
                and (lay not in self.config.only_nets_with_pads_on or lay in pads_on)
            ]
            if not layers:
                held = allowed or [
                    lay for lay in self.layers
                    if lay not in self.config.only_nets_with_pads_on
                ]  # fmt: skip
                raise ForgeError(
                    f"{WHERE}: {name} is held to {', '.join(held) or 'no layer'}, "
                    "none of which the router routes on"
                )
            width = rules.track_width(name)
            gap = max(rules.netclass(name)[1], rules.min_clearance)
            if name not in self.ids:
                continue
            net = _Net(
                name=name, nid=self.ids[name], width_nm=width, neck_nm=None,
                via_nm=rules.via_size(name), clear=gap / 1e6, layers=layers,
                vias=name not in self.config.no_vias and len(layers) > 1,
                pieces=[], snap={}, names=[], points=[],
            )  # fmt: skip
            if net.vias:
                names_ = [self.layers[k] for k in layers]
                net.micro = [
                    (names_.index(a), names_.index(b), (a, b))
                    for a, b in self.pairs
                    if a in names_ and b in names_
                ]
            if net.micro:
                mv = self.config.microvias
                assert mv is not None
                mw, md = rules.microvia_size(name)
                net.micro_nm = (
                    mw if mv.width_mm is None else round(mv.width_mm * 1e6),
                    md if mv.drill_mm is None else round(mv.drill_mm * 1e6),
                )
                if net.micro_nm[1] >= net.micro_nm[0]:
                    raise ForgeError(
                        f"{WHERE}: {name}'s microvia drill "
                        f"{net.micro_nm[1] / 1e6:g} mm is no less than its ring "
                        f"{net.micro_nm[0] / 1e6:g} mm"
                    )
            for cluster in pieces:
                self._terminals(net, cluster.items)
            out[name] = net
        return out

    def _terminals(self, net: _Net, items: list[Item]) -> None:
        """One cluster's terminal states (layer, cell) and their exact
        points: a pad's centre on each layer it has copper on, an existing
        via's on every layer, every cell along an existing track. A state's
        layer is its index into the net's own layers, as its search reads
        it."""
        g = self.grid
        states: list[tuple[int, int, str]] = []
        points: list[tuple[float, float]] = []
        name = ""
        for item in items:
            if item.kind in ("pad", "via"):
                at = _centre(item)
                c = g.cell(*_mm(at))
                points.append(_mm(at))
                on = item.flashes if item.flashes is not None else item.layers
                for k, lay in enumerate(self.layers[i] for i in net.layers):
                    if lay in on:
                        states.append((k, c, item.kind))
                        net.snap[k * g.n + c] = at
                if item.kind == "pad" and not name:
                    name = item.name
            elif item.kind in ("track", "arc"):
                lay = next(iter(item.layers))
                if lay not in self.layers or self.layers.index(lay) not in net.layers:
                    continue
                k = net.layers.index(self.layers.index(lay))
                for shape in item.shapes:
                    _, caps = _pieces(shape, self.p / 4)
                    for ax, ay, bx, by, _r in caps:
                        points += [(ax, ay), (bx, by)]
                        a, b = g.ij(ax, ay), g.ij(bx, by)
                        for i, j in _raster([a, b]):
                            states.append((k, i * g.w + j, "track"))
        if not states:
            where = name or (items[0].name if items else "a piece")
            raise ForgeError(
                f"grid router: {net.name}'s {where} is on no layer it may route "
                f"on ({', '.join(self.layers[k] for k in net.layers)})"
            )
        net.pieces.append(states)
        net.points.append(points)
        net.names.append(name or items[0].name)

    def _keeps(
        self,
    ) -> list[tuple[set[str], tuple[float, float, float, float], set[str]]]:
        """The keep_clear areas: (layers, box in mm, nets allowed)."""
        out = []
        for kc in self.config.keep_clear:
            box = self.copper.courtyards.get(kc.ref)
            if box is None:
                raise ForgeError(
                    f"{WHERE}: keep_clear names {kc.ref}, which has no courtyard "
                    "on the board"
                )
            for lay in kc.layers:
                if lay not in self.copper_layers:
                    raise ForgeError(f"{WHERE}: keep_clear {kc.ref}: no layer {lay}")
            own = {
                i.net for i in self.copper.items
                if i.kind == "pad" and i.footprint == kc.ref and i.net
            }  # fmt: skip
            mm = (box[0] / 1e6, box[1] / 1e6, box[2] / 1e6, box[3] / 1e6)
            out.append((set(kc.layers), mm, own | set(kc.allow)))
        return out

    def _stamp_board(self) -> None:
        """Every fixed obstacle into every plane it blocks."""
        g, p = self.grid, self.p
        tol = p / 4
        obstacles: list[
            tuple[frozenset[str] | None, list[Ring], list[Capsule], float, int]
        ] = []
        drilled: list[tuple[list[Ring], list[Capsule], float]] = []
        smd: list[tuple[frozenset[str], list[Ring], list[Capsule]]] = []
        for item in self.copper.items:
            owner = self._owner(item)
            clear = self._clearance(item)
            if item.kind in ("pad", "via"):
                flashed = item.flashes if item.flashes is not None else item.layers
                for shape in item.shapes:
                    rings, caps = _pieces(shape, tol)
                    obstacles.append((frozenset(flashed), rings, caps, clear, owner))
                if item.hole is not None:
                    rings, caps = _pieces(item.hole, tol)
                    obstacles.append(
                        (frozenset(item.layers), rings, caps,
                         max(clear, self.min_hole), owner)
                    )  # fmt: skip
                    drilled.append((rings, caps, item.hole.width / 2e6))
                elif item.kind == "pad" and item.name not in self.via_pads:
                    for shape in item.shapes:
                        smd.append((frozenset(flashed), *_pieces(shape, tol)))
            else:
                for shape in item.shapes:
                    rings, caps = _pieces(shape, tol)
                    obstacles.append(
                        (frozenset(item.layers), rings, caps, clear, owner)
                    )
        for pour in self.copper.pours:
            owner = self.ids.get(pour.net, NO_NET)
            clear = self._clearance(pour)
            for shape in pour.shapes:
                rings, caps = _pieces(shape, tol)
                obstacles.append((frozenset(pour.layers), rings, caps, clear, owner))
        for edge in self.copper.edges:
            for shape in edge.shapes:
                rings, caps = _pieces(shape, tol)
                obstacles.append((None, rings, caps, self.min_edge, NO_NET))
        outside = self._outside()
        planes = [(lay, r, pl, "tracks") for (lay, r), pl in self.track_planes.items()]
        planes += [(lay, r, pl, "vias") for (lay, r), pl in self.via_planes.items()]
        for lay, r, plane, kind in planes:
            plane.stamp(outside, NO_NET)
            for layers, rings, caps, clear, owner in obstacles:
                if layers is not None and lay not in layers:
                    continue
                keep = clear + r + p + SLACK_MM
                plane.stamp(g.runs(g.grown(rings, caps, keep)), owner)
            for layers, area, _name, forbids in self.copper.keepouts:
                if lay in layers and kind in forbids:
                    rings, caps = _pieces(area, tol)
                    plane.stamp(g.runs(g.grown(rings, caps, r + p + SLACK_MM)), NO_NET)
        # A new via's ring and its hole keep MASK_NM off every SMD pad, its
        # own net's too, as kforge places vias (Copper.smd_pad_at_via).
        wv, dv = (v / 1e6 for v in self.max_via)
        reach = max(wv / 2, dv / 2 + MASK_NM / 1e6) + p + SLACK_MM
        for _, rings, caps in smd:
            _fill_runs(self.no_via, g.runs(g.grown(rings, caps, reach)))
        # A microvia only meets the pads on its own two layers.
        micro = [n.micro_nm for n in self.nets.values() if n.micro]
        if micro:
            wm, dm = (max(v) / 1e6 for v in zip(*micro, strict=True))
            reach = max(wm / 2, dm / 2 + MASK_NM / 1e6) + p + SLACK_MM
            for span, no_micro in self.no_micro.items():
                for layers, rings, caps in smd:
                    if layers & set(span):
                        _fill_runs(no_micro, g.runs(g.grown(rings, caps, reach)))
        # Hole to hole, whatever the nets: a terminal via of the net being
        # routed is a drilled hole too.
        # A microvia's laser hole is held to it too, conservatively.
        drill = max([dv] + [n.micro_nm[1] / 1e6 for n in self.nets.values() if n.micro])
        for rings, caps, _half in drilled:
            keep = self.h2h + drill / 2 + p + SLACK_MM
            _fill_runs(self.holes, g.runs(g.grown(rings, caps, keep)))

    def _outside(self) -> list[tuple[int, int]]:
        """The cells outside the board's outline (even-odd over every line
        drawn on Edge.Cuts, so a cut-out is outside too), as runs."""
        g = self.grid
        segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for shape in self.copper.outline:
            if isinstance(shape, Arc):
                pts, _ = _chords(shape, self.p / 4)
                segs += pairwise(pts)
            elif isinstance(shape, Seg):
                segs.append((_mm(shape.a), _mm(shape.b)))
            else:
                for ring in _pieces(shape, self.p / 4)[0]:
                    segs += [
                        (ring[k], ring[(k + 1) % len(ring)]) for k in range(len(ring))
                    ]
        inside: dict[int, list[tuple[int, int]]] = {}
        ys = [q[1] for seg in segs for q in seg]
        for i in g._rows(min(ys), max(ys)):
            y = g.y0 + i * g.p
            xs = sorted(
                x1 + (y - y1) * (x2 - x1) / (y2 - y1)
                for (x1, y1), (x2, y2) in segs
                if (y1 > y) != (y2 > y)
            )
            for a, b in zip(xs[::2], xs[1::2], strict=False):
                j0 = max(math.ceil((a - g.x0) / g.p), 0)
                j1 = min(math.floor((b - g.x0) / g.p), g.w - 1)
                if j0 <= j1:
                    inside.setdefault(i, []).append((j0, j1))
        out = []
        for i in range(g.h):
            j = 0
            for j0, j1 in sorted(inside.get(i, [])):
                if j0 > j:
                    out.append((i * g.w + j, i * g.w + j0))
                j = max(j, j1 + 1)
            if j < g.w:
                out.append((i * g.w + j, i * g.w + g.w))
        return out

    def _neck(self, net: _Net) -> None:
        """The cells near the net's own pads where it necks."""
        if not net.neck_nm:
            return
        g = self.grid
        for states in net.pieces:
            for _, c, kind in states:
                if kind != "pad":
                    continue
                x, y = g.xy(c)
                cap = (x, y, x, y, self.config.neck_mm)
                for s, e in g.runs(g.capsule(cap)):
                    net.neck_cells.update(range(s, e))

    # --- routed copper

    def _spans_of(
        self, net: _Net, route: _Route, lay: str, r: float
    ) -> Iterator[tuple[int, int, int]]:
        """The cells of a plane on lay at radius r the net's routed copper
        reaches: its tracks on that layer, its through vias on every one and
        its microvias on their own two."""
        g, p = self.grid, self.p
        for layer, width_nm, pts in route.tracks:
            if layer != lay:
                continue
            keep = width_nm / 2e6 + net.clear + r + p + SLACK_MM
            for a, b in pairwise(pts):
                yield from g.capsule((a[0], a[1], b[0], b[1], keep))
        for x, y, span in route.vias:
            if span and lay not in span:
                continue
            width, drill = net.via_size(span)
            ring = width / 2 + net.clear + r + p + SLACK_MM
            hole = drill / 2 + max(net.clear, self.min_hole) + r + p + SLACK_MM
            yield from g.capsule((x, y, x, y, max(ring, hole)))

    def block(self, net: _Net, route: _Route) -> None:
        """Stamp a net's routed copper, soft, in every plane."""
        g = self.grid
        for (lay, r), plane in self.track_planes.items():
            plane.add(net.name, g.runs(self._spans_of(net, route, lay, r)))
        for (lay, r), plane in self.via_planes.items():
            plane.add(net.name, g.runs(self._spans_of(net, route, lay, r)))
        self._bucket(net, route)

    def _bucket(self, net: _Net, route: _Route) -> None:
        for x, y, span in route.vias:
            b = (int(x // self.bucket), int(y // self.bucket))
            drill = net.via_size(span)[1]
            self.new_vias.setdefault(b, []).append((x, y, drill, net.name))

    def freeze(self, net: _Net, route: _Route) -> None:
        """Stamp a net's routed copper hard, as fixed copper is: no other
        net may come near it from now on, and it is never ripped up."""
        g = self.grid
        planes = [*self.track_planes.items(), *self.via_planes.items()]
        for (lay, r), plane in planes:
            plane.stamp(g.runs(self._spans_of(net, route, lay, r)), net.nid)
        self._bucket(net, route)
        self.frozen.add(net.name)

    def guard(self, feeds: list[tuple[str, Capsule]]) -> None:
        """The rf guard band: on the copper layers next to each feed track's
        layer, a band `guard_mm` past each edge of the track that no net
        but guard_net may route in."""
        rf = self.config.rf
        if rf is None or rf.guard_mm <= 0 or not feeds:
            return
        g, p = self.grid, self.p
        owner = self.ids[rf.guard_net] if rf.guard_net else NO_NET
        order = self.copper_layers
        planes = [*self.track_planes.items(), *self.via_planes.items()]
        for layer, (ax, ay, bx, by, half) in feeds:
            k = order.index(layer)
            near = {order[i] for i in (k - 1, k + 1) if 0 <= i < len(order)}
            for (lay, r), plane in planes:
                if lay in near:
                    cap = (ax, ay, bx, by, half + rf.guard_mm + r + p + SLACK_MM)
                    plane.stamp(g.runs(g.capsule(cap)), owner)

    def unblock(self, net: _Net) -> None:
        if net.name in self.frozen:
            return
        for plane in self.track_planes.values():
            plane.remove(net.name)
        for plane in self.via_planes.values():
            plane.remove(net.name)
        for vias in self.new_vias.values():
            vias[:] = [v for v in vias if v[3] != net.name]

    def _via_neighbours(self, net: _Net, x: float, y: float, drill: float) -> int:
        """Other nets' new vias whose holes a via here would bring inside
        the hole-to-hole rule."""
        bi, bj = int(x // self.bucket), int(y // self.bucket)
        hits = 0
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                for vx, vy, vd, owner in self.new_vias.get((bi + di, bj + dj), ()):
                    if owner == net.name:
                        continue
                    if (
                        math.hypot(vx - x, vy - y)
                        <= drill / 2 + vd / 2 + self.h2h + self.p
                    ):
                        hits += 1
        return hits

    def conflicts(self, net: _Net, route: _Route) -> list[tuple[str, int]]:
        """(layer, cell) where this net's copper is within reach of another
        net's routed copper. Its own counts once in each plane."""
        g = self.grid
        out = []
        for layer, width_nm, pts in route.tracks:
            r = net.r_neck if width_nm != net.width_nm else net.r_wide
            soft = self.track_planes[(layer, r)].soft
            verts = [g.ij(x, y) for x, y in pts]
            for i, j in _raster(verts):
                c = i * g.w + j
                if soft[c] > 1:
                    out.append((layer, c))
        for x, y, span in route.vias:
            c = g.cell(x, y)
            planes = (
                [self.via_planes[(lay, net.r_micro)] for lay in span]
                if span
                else [self.via_planes[(lay, net.r_via)] for lay in self.copper_layers]
            )
            hit = any(plane.soft[c] > 1 for plane in planes) or (
                self._via_neighbours(net, x, y, net.via_size(span)[1]) > 0
            )
            if hit:
                out += [
                    (self.layers[k], c)
                    for k in net.layers
                    if not span or self.layers[k] in span
                ]
        return out

    # --- routing one net

    def route_net(
        self, net: _Net, margin: float, pres: float = 0.0, strict: bool = False
    ) -> _Route:
        """Join every piece of the net as a tree, nearest first."""
        return _NetRun(self, net, pres, strict).route(margin)

    def order(self) -> list[str]:
        def hpwl(n: _Net) -> float:
            pts = [q for ps in n.points for q in ps]
            xs, ys = [q[0] for q in pts], [q[1] for q in pts]
            return max(xs) - min(xs) + max(ys) - min(ys)

        held = set(self.config.net_layers) | set(self.config.no_vias)
        return [
            n.name
            for n in sorted(
                self.nets.values(),
                key=lambda n: (n.name not in held, -n.width_nm, hpwl(n), n.name),
            )
        ]

    # --- the negotiation

    def run(self, passes: int) -> tuple[dict[str, _Route], dict[str, str]]:
        frozen, frozen_failed = self.route_rf()
        names = [n for n in self.order() if n not in self.rf]
        routes, failed = self.negotiate(names, passes)
        return {**frozen, **routes}, {**frozen_failed, **failed}

    def route_rf(self) -> tuple[dict[str, _Route], dict[str, str]]:
        """The rf nets, first, on a board with no other routed copper yet;
        then frozen, with their guard band. The guard is laid under the rf
        nets' tracks already on the board too."""
        routes: dict[str, _Route] = {}
        failed: dict[str, str] = {}
        if self.config.rf is None:
            return routes, failed
        feeds: list[tuple[str, Capsule]] = []
        rf_nets = set(self.config.rf.nets)
        for item in self.copper.items:
            if item.kind in ("track", "arc") and item.net in rf_nets:
                lay = next(iter(item.layers))
                for shape in item.shapes:
                    feeds += [(lay, cap) for cap in _pieces(shape, self.p / 4)[1]]
        self.guard(feeds)
        for name in self.rf:
            net = self.nets[name]
            try:
                try:
                    route = self.route_net(net, NEAR_MM)
                except _Failure:
                    route = self.route_net(net, WIDE_MM)
            except _Failure as e:
                failed[name] = str(e)
                self._say(f"rf: {e}")
                continue
            self.freeze(net, route)
            routes[name] = route
            self.guard(
                [
                    (layer, (a[0], a[1], b[0], b[1], width_nm / 2e6))
                    for layer, width_nm, pts in route.tracks
                    for a, b in pairwise(pts)
                ]
            )
            self._say(f"rf: routed {name} first, now fixed")
        return routes, failed

    def negotiate(
        self, names: list[str], passes: int
    ) -> tuple[dict[str, _Route], dict[str, str]]:
        routes: dict[str, _Route] = {}
        failed: dict[str, str] = {}
        if not names:
            return routes, failed
        pres = PRESENT_START
        todo = list(names)
        best_cells = 10**9
        best: dict[str, _Route] = {}
        best_failed: dict[str, str] = {}
        for it in range(passes):
            failed = {}
            for name in todo:
                net = self.nets[name]
                self.unblock(net)
                routes.pop(name, None)
                try:
                    try:
                        route = self.route_net(net, NEAR_MM, pres)
                    except _Failure:
                        route = self.route_net(net, WIDE_MM, pres)
                except _Failure as e:
                    failed[name] = str(e)
                    continue
                routes[name] = route
                self.block(net, route)
            bad = {
                n: c for n in routes if (c := self.conflicts(self.nets[n], routes[n]))
            }
            cells = sum(len(c) for c in bad.values())
            nvias = sum(len(r.vias) for r in routes.values())
            self._say(
                f"pass {it + 1}: {len(routes)}/{len(names)} routed, {len(bad)} in "
                f"conflict ({cells} cells), {nvias} vias, present cost {pres:.2f}"
            )
            for name, why in failed.items():
                self._say(f"  {why}")
            if not bad and not failed:
                return routes, {}
            if (
                not failed and it >= ENDGAME_FROM and it % ENDGAME_EVERY == 0
                and len(bad) <= ENDGAME_MAX and self.endgame(routes, bad)
            ):  # fmt: skip
                return routes, {}
            score = cells + 1000 * len(failed)
            if score < best_cells or not best:
                best, best_failed = dict(routes), dict(failed)
            for hits in bad.values():
                for lay, c in hits:
                    self._bump(lay, c)
            pres = min(pres * PRESENT_GROWTH, PRESENT_MAX)
            stalled = it >= 3 and score >= best_cells
            best_cells = min(best_cells, score)
            todo = (
                list(names)
                if stalled
                else [n for n in names if n in bad or n not in routes]
            )
        return self._settle(best, best_failed, passes)

    def _bump(self, lay: str, c: int) -> None:
        """History where two nets fought, over a few cells round it."""
        if lay not in self.hist:
            return
        g = self.grid
        hist = self.hist[lay]
        i, j = divmod(c, g.w)
        step = self.config.history_step
        for ii in range(max(i - 2, 0), min(i + 3, g.h)):
            for jj in range(max(j - 2, 0), min(j + 3, g.w)):
                hist[ii * g.w + jj] += step

    def _settle(
        self, routes: dict[str, _Route], failed: dict[str, str], passes: int
    ) -> tuple[dict[str, _Route], dict[str, str]]:
        """The best pass, less every net still in conflict: what is left
        keeps every clearance the grid knows."""
        for net in self.nets.values():
            self.unblock(net)  # a frozen net stays
        for name, route in routes.items():
            self.block(self.nets[name], route)
        routes = dict(routes)
        failed = dict(failed)
        while True:
            bad = [n for n in routes if self.conflicts(self.nets[n], routes[n])]
            if not bad:
                return routes, failed
            for name in bad:
                self.unblock(self.nets[name])
                routes.pop(name)
                failed[name] = f"{name}: still in conflict after {passes} passes"

    def endgame(self, routes: dict[str, _Route], bad: dict[str, list]) -> bool:
        """Clear the last conflicts the negotiation leaves: rip up the nets
        in conflict, and from the second round every net with copper near
        them, and route that group again with other nets blocking outright,
        in several orders, until one fits. A failed order puts the old
        routes back. True when no conflict is left."""
        g = self.grid
        reach = int(1.5 / self.p)

        def near(cells: list[tuple[str, int]]) -> set[str]:
            spots = [divmod(c, g.w) for _, c in cells]
            found = set()
            for name, route in routes.items():
                pts = [q for _, _, ps in route.tracks for q in ps]
                pts += [(x, y) for x, y, _ in route.vias]
                for x, y in pts:
                    i, j = g.ij(x, y)
                    if any(
                        abs(i - a) <= reach and abs(j - b) <= reach for a, b in spots
                    ):
                        found.add(name)
                        break
            return found

        def hpwl(name: str) -> float:
            pts = [q for ps in self.nets[name].points for q in ps]
            return (
                max(q[0] for q in pts)
                - min(q[0] for q in pts)
                + max(q[1] for q in pts)
                - min(q[1] for q in pts)
            )

        for round_ in range(4):
            cells = [c for cs in bad.values() for c in cs]
            group = set(bad) | (near(cells) if round_ else set())
            kept = {n: routes[n] for n in group if n in routes}
            base = sorted(group, key=lambda n: (hpwl(n), n))
            orders = [base, base[::-1]] + [
                base[k:] + base[:k] for k in range(1, len(base))
            ]
            for order in orders[:8]:
                for name in group:
                    self.unblock(self.nets[name])
                    routes.pop(name, None)
                ok = True
                for name in order:
                    try:
                        route = self.route_net(
                            self.nets[name], WIDE_MM, 0.0, strict=True
                        )
                    except _Failure:
                        ok = False
                        break
                    routes[name] = route
                    self.block(self.nets[name], route)
                if ok and not any(
                    self.conflicts(self.nets[n], routes[n]) for n in routes
                ):
                    self._say(f"endgame: cleared by routing {len(group)} nets strictly")
                    return True
                for name in list(routes):
                    if name in group:
                        self.unblock(self.nets[name])
                        routes.pop(name)
                for name, route in kept.items():
                    routes[name] = route
                    self.block(self.nets[name], route)
            self._say(f"endgame round {round_ + 1}: {len(group)} nets, no order fits")
        return False

    def _say(self, line: str) -> None:
        self.log.append(line)
        self.say(line)


def _centre(item: Item) -> tuple[int, int]:
    """Where a route ends on a pad or via: the centre of its first shape,
    which a convex pad always has copper on."""
    shape = item.shapes[0]
    if isinstance(shape, Circle):
        return shape.c
    if isinstance(shape, Seg):
        return (shape.a[0] + shape.b[0]) // 2, (shape.a[1] + shape.b[1]) // 2
    if isinstance(shape, Rect):
        return shape.x + shape.w // 2, shape.y + shape.h // 2
    box = shape.box()
    return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2


# --- one net's search -----------------------------------------------------------

UNSEEN = -2.0  # a state's step cost not asked yet; -1.0 where the net may not go


class _NetRun:
    """Routing one net once: which cells it may use and what each costs,
    read from the planes as the search asks."""

    def __init__(self, router: _Router, net: _Net, pres: float, strict: bool):
        self.r = router
        self.net = net
        self.pres = pres
        self.strict = strict
        g = router.grid
        self.n, self.w = g.n, g.w
        lays = [router.layers[k] for k in net.layers]
        self.lays = lays
        self.wide = [router.track_planes[(lay, net.r_wide)] for lay in lays]
        self.narrow = [router.track_planes[(lay, net.r_neck)] for lay in lays]
        self.base = [router.base[k] for k in net.layers]
        self.hist = [router.hist[lay] for lay in lays]
        self.via_planes = [
            router.via_planes[(lay, net.r_via)] for lay in router.copper_layers
        ]
        # Each microvia pair: its layers (indexes into lays), names, planes.
        self.micro = [
            (ka, kb, span, [router.via_planes[(lay, net.r_micro)] for lay in span])
            for ka, kb, span in net.micro
        ]
        mv = router.config.microvias
        self.micro_cost_base = mv.cost if mv is not None else 0.0
        self.keeps = [
            (lays_, box, allowed)
            for lays_, box, allowed in router.keeps
            if net.name not in allowed
        ]
        # Hole-to-hole between this net's own vias, in cells, rounded up.
        self.spacing = (net.via_d + router.h2h) / router.p + 1
        self.own_vias: list[tuple[int, int]] = []
        self.no_via_here: set[int] = set()
        self.hscale = min([1.0, *self.base])

    # --- what a cell allows

    def _plane(self, k: int, c: int):
        return self.narrow[k] if c in self.net.neck_cells else self.wide[k]

    def free(self, k: int, c: int) -> bool:
        plane = self._plane(k, c)
        v = plane.hard[c]
        ok = (v == 0 or v == self.net.nid) and not (self.strict and plane.soft[c])
        if ok and self.keeps:
            ok = not self._kept(c, self.lays[k], self.net.r_wide)
        return ok

    def _kept(self, c: int, lay: str | None, r: float) -> bool:
        x, y = self.r.grid.xy(c)
        for lays, (x0, y0, x1, y1), _ in self.keeps:
            if lay is not None and lay not in lays:
                continue
            if x0 - r <= x <= x1 + r and y0 - r <= y <= y1 + r:
                return True
        return False

    def cost(self, k: int, c: int) -> float:
        base = self.base[k]
        return base * (1.0 + self.hist[k][c]) + self.pres * self._plane(k, c).soft[c]

    def _step(self, k: int, c: int) -> float:
        """A step onto (k, c): its cost, or -1.0 where the net may not go
        (free and cost in one, for the search's sake)."""
        net = self.net
        plane = self.narrow[k] if c in net.neck_cells else self.wide[k]
        v = plane.hard[c]
        if (v != 0 and v != net.nid) or (self.strict and plane.soft[c]):
            return -1.0
        if self.keeps and self._kept(c, self.lays[k], net.r_wide):
            return -1.0
        return self.base[k] * (1.0 + self.hist[k][c]) + self.pres * plane.soft[c]

    def _spaced(self, c: int) -> bool:
        """Whether a via here keeps hole to hole from the net's own new
        vias, and is not on a spot a looped path was kept off."""
        if c in self.no_via_here:
            return False
        i, j = divmod(c, self.w)
        return all(math.hypot(i - a, j - b) >= self.spacing for a, b in self.own_vias)

    def via_ok(self, c: int) -> bool:
        """Whether the net may put a through via here."""
        return self.net.vias and self._spaced(c) and self._via_ok(c)

    def _via_ok(self, c: int) -> bool:
        r = self.r
        if r.no_via[c] or r.holes[c]:
            return False
        nid = self.net.nid
        for plane in self.via_planes:
            v = plane.hard[c]
            if (v != 0 and v != nid) or (self.strict and plane.soft[c]):
                return False
        if self.keeps and self._kept(c, None, self.net.r_via):
            return False
        if self.strict:
            x, y = r.grid.xy(c)
            if r._via_neighbours(self.net, x, y, self.net.via_d):
                return False
        return True

    def via_cost(self, c: int) -> float:
        r = self.r
        soft = sum(plane.soft[c] for plane in self.via_planes)
        if self.pres:
            x, y = r.grid.xy(c)
            soft += r._via_neighbours(self.net, x, y, self.net.via_d)
        return r.config.via_cost + self.pres * soft * 10

    def micro_ok(self, m: int, c: int) -> bool:
        """Whether the net may put microvia pair m's microvia here."""
        return self._spaced(c) and self._micro_ok(m, c)

    def _micro_ok(self, m: int, c: int) -> bool:
        r = self.r
        _, _, span, planes = self.micro[m]
        if r.no_micro[span][c] or r.holes[c]:
            return False
        nid = self.net.nid
        for plane in planes:
            v = plane.hard[c]
            if (v != 0 and v != nid) or (self.strict and plane.soft[c]):
                return False
        if self.keeps and any(self._kept(c, lay, self.net.r_micro) for lay in span):
            return False
        if self.strict:
            x, y = r.grid.xy(c)
            if r._via_neighbours(self.net, x, y, self.net.micro_nm[1] / 1e6):
                return False
        return True

    def micro_cost(self, m: int, c: int) -> float:
        r = self.r
        soft = sum(plane.soft[c] for plane in self.micro[m][3])
        if self.pres:
            x, y = r.grid.xy(c)
            soft += r._via_neighbours(self.net, x, y, self.net.micro_nm[1] / 1e6)
        return self.micro_cost_base + self.pres * soft * 10

    def via_span(self, c: int, ka: int, kb: int) -> tuple[str, ...]:
        """What a layer change from ka to kb at c is drawn as: a microvia's
        two layers where one may go and costs no more, else () for a
        through via."""
        for m, (a, b, span, _) in enumerate(self.micro):
            if {a, b} != {ka, kb} or not self.micro_ok(m, c):
                continue
            if not self.via_ok(c) or self.micro_cost(m, c) <= self.via_cost(c):
                return span
        return ()

    # --- the tree

    def route(self, margin: float) -> _Route:
        net, g, n = self.net, self.r.grid, self.n
        pieces = list(range(len(net.pieces)))
        # Start from a piece with a pad: a better root than a lone via.
        pieces.sort(key=lambda k: all(kind != "pad" for _, _, kind in net.pieces[k]))
        first = pieces[0]
        tree: set[int] = {k * n + c for k, c, _ in net.pieces[first]}
        done = [first]
        todo = pieces[1:]
        route = _Route([], [])
        while todo:

            def gap(k: int) -> float:
                return min(
                    abs(a[0] - b[0]) + abs(a[1] - b[1])
                    for a in net.points[k]
                    for d in done
                    for b in net.points[d]
                )

            todo.sort(key=lambda k: (gap(k), k))
            target = todo.pop(0)
            done.append(target)
            targets = {k * n + c for k, c, _ in net.pieces[target]}
            if targets & tree:
                continue
            path = self._connect(tree, targets, margin, net.names[target])
            tracks, vias, drawn = self._draw(path)
            route.tracks += tracks
            route.vias += vias
            for x, y, span in vias:
                i, j = g.ij(x, y)
                self.own_vias.append((i, j))
                for k, lay in enumerate(self.lays):
                    if not span or lay in span:
                        tree.add(k * n + i * g.w + j)
            tree |= drawn
            tree |= targets
        return route

    def _connect(self, tree: set[int], targets: set[int], margin: float, name: str):
        g, n, w = self.r.grid, self.n, self.w
        tcells = [divmod(s % n, w) for s in targets]
        tbox = (min(t[0] for t in tcells), max(t[0] for t in tcells),
                min(t[1] for t in tcells), max(t[1] for t in tcells))  # fmt: skip

        def dist(s: int) -> float:
            i, j = divmod(s % n, w)
            di = tbox[0] - i if i < tbox[0] else i - tbox[1] if i > tbox[1] else 0
            dj = tbox[2] - j if j < tbox[2] else j - tbox[3] if j > tbox[3] else 0
            return math.hypot(di, dj)

        d = {s: dist(s) for s in tree}
        least = min(d.values())
        sources = {s for s, v in d.items() if v <= least + NEAR_MM / self.r.p}
        cells = [divmod(s % n, w) for s in sources] + tcells
        m = int(margin / self.r.p)
        win = (max(min(c[0] for c in cells) - m, 0), min(max(c[0] for c in cells) + m, g.h - 1),
               max(min(c[1] for c in cells) - m, 0), min(max(c[1] for c in cells) + m, g.w - 1))  # fmt: skip
        for _ in range(4):
            path = self._search(sources, targets, tbox, win)
            if path is None:
                raise _Failure(f"{self.net.name}: no path to {name}")
            # Two layer changes of one path closer than hole to hole: the
            # search checks back along the path, which a path that loops
            # back on itself can outrun. Keep vias off the second spot.
            spots = [path[k] % n for k in range(1, len(path))
                     if path[k] // n != path[k - 1] // n]  # fmt: skip
            close = next(
                (b for a_i, a in enumerate(spots) for b in spots[a_i + 1:]
                 if math.dist(divmod(a, w), divmod(b, w)) < self.spacing),
                None,
            )  # fmt: skip
            if close is None:
                return path
            self.no_via_here.add(close)
        raise _Failure(f"{self.net.name}: no path to {name} with its vias spaced")

    def _search(self, sources: set[int], targets: set[int], tbox, win):
        """A* from the sources to any target, inside the window win (rows
        i0..i1, columns j0..j1). Every array the search keeps covers the
        window alone, with a border of cells it may not enter: a state is
        (layer, row, column) inside it, numbered k * pl + row * ww + col.
        Returns the path as the router's states, or None."""
        n, w = self.n, self.w
        nl = len(self.net.layers)
        i0, i1, j0, j1 = win
        ww, wh = j1 - j0 + 3, i1 - i0 + 3
        pl = ww * wh
        size = pl * nl
        oi, oj = i0 - 1, j0 - 1  # the router's row and column of window (0, 0)
        ti0, ti1 = tbox[0] - oi, tbox[1] - oi
        tj0, tj1 = tbox[2] - oj, tbox[3] - oj
        hs = self.hscale
        sq2 = math.sqrt(2) - 2

        def h(i: int, j: int) -> float:
            di = ti0 - i if i < ti0 else i - ti1 if i > ti1 else 0
            dj = tj0 - j if j < tj0 else j - tj1 if j > tj1 else 0
            return hs * (di + dj + sq2 * min(di, dj))

        def local(s: int) -> int:
            k, c = divmod(s, n)
            i, j = divmod(c, w)
            if i0 <= i <= i1 and j0 <= j <= j1:
                return k * pl + (i - oi) * ww + (j - oj)
            return -1

        # Each state's step cost, asked once: other nets' copper stays put
        # while one net routes. The border costs -1.0, so no step leaves.
        cost = array("d", [UNSEEN]) * size
        edge = array("d", [-1.0]) * ww
        for k in range(nl):
            base = k * pl
            cost[base : base + ww] = edge
            cost[base + pl - ww : base + pl] = edge
            for row in range(base + ww, base + pl - ww, ww):
                cost[row] = cost[row + ww - 1] = -1.0
        # Sources and targets may be entered where the rules would not let
        # the net go (a pad's own centre).
        is_target = bytearray(size)
        for s in targets:
            li = local(s)
            if li >= 0:
                is_target[li] = 1
                cost[li] = self.cost(*divmod(s, n))
        starts = []
        for s in sources:
            li = local(s)
            if li >= 0:
                cost[li] = self.cost(*divmod(s, n))
                starts.append(li)
        g_ = array("d", [math.inf]) * size
        came = array("i", [-2]) * size  # -2 until the state is closed
        # How far the path into a closed state has run on its layer since
        # its last layer change; inf if it has none. Within hole-to-hole
        # reach of one, a via would be too close to it: the straight
        # distance is never more than the path's. Single precision does:
        # _connect checks the path's vias again.
        since = array("f", [math.inf]) * size
        spacing = self.spacing
        # The layer changes a cell allows, asked once: 0 not yet, 1 yes, 2 no.
        through = bytearray(pl)
        through_cost = array("d", [-1.0]) * pl  # -1.0 until asked
        micro_at: list[list[tuple[int, int]]] = [[] for _ in range(nl)]
        for m, (ka, kb, _, _) in enumerate(self.micro):
            micro_at[ka].append((m, kb))
            micro_at[kb].append((m, ka))
        micro = [bytearray(pl) for _ in self.micro]
        micro_cost = [array("d", [-1.0]) * pl for _ in self.micro]
        vias = self.net.vias and nl > 1
        steps = [(di * ww + dj, di, dj, st, code) for di, dj, st, code in _STEPS]
        step_cost, spaced = self._step, self._spaced
        heappush, heappop = heapq.heappush, heapq.heappop

        openq: list[tuple[float, float, int, int, int]] = []
        for li in starts:
            g_[li] = 0.0
            i, j = divmod(li % pl, ww)
            heappush(openq, (h(i, j), 0.0, li, -1, -1))
        while openq:
            _, gc, s, parent, d = heappop(openq)
            if came[s] != -2:
                continue
            came[s] = parent
            if parent >= 0:
                if parent // pl != s // pl:
                    since[s] = 0.0
                else:
                    gone = parent - s
                    since[s] = since[parent] + (
                        1.0 if gone in (1, -1, ww, -ww) else _SQRT2
                    )
            if is_target[s]:
                out = [s]
                while came[out[-1]] >= 0:
                    out.append(came[out[-1]])
                path = []
                for li in reversed(out):
                    k, r = divmod(li, pl)
                    i, j = divmod(r, ww)
                    path.append(k * n + (i + oi) * w + (j + oj))
                return path
            k, r = divmod(s, pl)
            i, j = divmod(r, ww)
            c = (i + oi) * w + (j + oj)
            for off, di, dj, st, code in steps:
                ns = s + off
                if came[ns] != -2:
                    continue
                cc = cost[ns]
                if cc == UNSEEN:
                    cc = cost[ns] = step_cost(k, c + di * w + dj)
                if cc < 0:
                    continue
                ng = gc + st * cc + (TURN if 0 <= d != code else 0.0)
                if ng < g_[ns]:
                    g_[ns] = ng
                    ni, nj = i + di, j + dj  # h(ni, nj), inline for speed
                    hi = ti0 - ni if ni < ti0 else ni - ti1 if ni > ti1 else 0
                    hj = tj0 - nj if nj < tj0 else nj - tj1 if nj > tj1 else 0
                    f = ng + hs * (hi + hj + sq2 * min(hi, hj))
                    heappush(openq, (f, ng, ns, s, code))
            if not vias or since[s] < spacing:
                continue
            # A layer change here: a through via to any layer, a microvia
            # to its pair's other layer; the cheaper where both may go.
            if through[r] == 0:
                through[r] = 1 if self._via_ok(c) else 2
            can_through = through[r] == 1
            pairs = []
            for m, k2 in micro_at[k]:
                if micro[m][r] == 0:
                    micro[m][r] = 1 if self._micro_ok(m, c) else 2
                if micro[m][r] == 1:
                    pairs.append((m, k2))
            if not (can_through or pairs) or not spaced(c):
                continue
            if can_through and through_cost[r] < 0:
                through_cost[r] = self.via_cost(c)
            for m, _ in pairs:
                if micro_cost[m][r] < 0:
                    micro_cost[m][r] = self.micro_cost(m, c)
            for k2 in range(nl):
                if k2 == k:
                    continue
                step = through_cost[r] if can_through else math.inf
                for m, kk in pairs:
                    if kk == k2 and micro_cost[m][r] < step:
                        step = micro_cost[m][r]
                if step == math.inf:
                    continue
                ns = k2 * pl + r
                if came[ns] != -2:
                    continue
                cc = cost[ns]
                if cc == UNSEEN:
                    cc = cost[ns] = step_cost(k2, c)
                if cc < 0:
                    continue
                ng = gc + step
                if ng < g_[ns]:
                    g_[ns] = ng
                    heappush(openq, (ng + h(i, j), ng, ns, s, -1))
        return None

    # --- drawing

    def _draw(self, path: list[int]):
        """Tracks and vias for one path, straightened run by run; and the
        states the drawn copper covers, which later branches may start
        from."""
        r, net, n, w = self.r, self.net, self.n, self.w
        g = r.grid
        tracks: list[tuple[str, int, list[tuple[float, float]]]] = []
        vias: list[_Via] = []
        drawn: set[int] = set()
        runs, cur = [], [path[0]]
        for s in path[1:]:
            if s // n != cur[-1] // n:
                runs.append(cur)
                x, y = g.xy(s % n)
                vias.append((x, y, self.via_span(s % n, cur[-1] // n, s // n)))
                cur = [s]
            else:
                cur.append(s)
        runs.append(cur)
        last = len(runs) - 1
        for ri, run in enumerate(runs):
            k = run[0] // n
            cells = [s % n for s in run]
            pieces, piece = [], [cells[0]]
            for c in cells[1:]:
                piece.append(c)
                if net.neck_nm and (c in net.neck_cells) != (
                    piece[0] in net.neck_cells
                ):
                    pieces.append(piece)
                    piece = [c]
            pieces.append(piece)
            on_path = set(cells)

            def ok(c: int, k: int = k, on_path: set[int] = on_path) -> bool:
                if c in on_path:
                    return True
                return self.free(k, c) and not self._plane(k, c).soft[c]

            for pi, pc in enumerate(pieces):
                if len(pc) < 2:
                    continue
                width = net.width_nm
                if net.neck_nm and (
                    pc[0] in net.neck_cells or pc[-1] in net.neck_cells
                ):
                    width = net.neck_nm
                verts = _smooth(ok, [divmod(c, w) for c in pc], g)
                pts = [g.xy(i * w + j) for i, j in verts]
                # A route ends on a pad's or via's own centre, not its cell's.
                if ri == 0 and pi == 0 and run[0] in net.snap:
                    pts[0] = _mm(net.snap[run[0]])
                if ri == last and pi == len(pieces) - 1 and run[-1] in net.snap:
                    pts[-1] = _mm(net.snap[run[-1]])
                tracks.append((r.layers[net.layers[k]], width, pts))
                drawn |= {k * n + i * w + j for i, j in _raster(verts)}
        return tracks, vias, drawn


# --- smoothing --------------------------------------------------------------------
# A* on an 8-connected grid walks any direction that is not 0, 45 or 90
# degrees as a staircase of cell steps: thousands of segments for the fab
# and for DRC. String pulling keeps a vertex only where the straight line
# past it would leave the free cells, within a corridor of the path walked,
# so the shape the costs gave the path survives.


def _line(a: tuple[int, int], b: tuple[int, int]) -> list[tuple[int, int]]:
    """The cells a straight line from a to b passes, sampled at half a cell."""
    steps = int(max(abs(b[0] - a[0]), abs(b[1] - a[1])) * 2) + 1
    out = []
    for k in range(steps + 1):
        t = k / steps
        cell = (round(a[0] + t * (b[0] - a[0])), round(a[1] + t * (b[1] - a[1])))
        if not out or out[-1] != cell:
            out.append(cell)
    return out


def _raster(verts: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Every cell along a polyline of cell vertices."""
    if len(verts) == 1:
        return list(verts)
    out: list[tuple[int, int]] = []
    for a, b in pairwise(verts):
        out += _line(a, b)
    return out


def _smooth(
    ok: Callable[[int], bool], cells: list[tuple[int, int]], g: _Grid, corridor: int = 4
) -> list[tuple[int, int]]:
    """The vertices of a straight-line path through the same free cells,
    within `corridor` cells of the original. The ends may be blocked (a
    pad's own centre)."""
    if len(cells) < 3:
        return list(cells)
    near: set[tuple[int, int]] = set()
    disk = [
        (di, dj)
        for di in range(-corridor, corridor + 1)
        for dj in range(-corridor, corridor + 1)
        if di * di + dj * dj <= corridor * corridor
    ]
    for i, j in cells:
        near.update((i + di, j + dj) for di, dj in disk)
    ends = {cells[0], cells[-1]}
    memo: dict[tuple[int, int], bool] = {}

    def free(c: tuple[int, int]) -> bool:
        if c in ends:
            return True
        got = memo.get(c)
        if got is None:
            got = (
                c in near and 0 <= c[0] < g.h and 0 <= c[1] < g.w
                and ok(c[0] * g.w + c[1])
            )  # fmt: skip
            memo[c] = got
        return got

    def visible(a: tuple[int, int], b: tuple[int, int]) -> bool:
        return all(free(c) for c in _line(a, b))

    out, i = [cells[0]], 0
    while i < len(cells) - 1:
        j = i + 1
        while j + 1 < len(cells) and visible(cells[i], cells[j + 1]):
            j += 1
        out.append(cells[j])
        i = j
    return out


# --- the entry point ----------------------------------------------------------------


def plan_grid_route(
    copper: Copper,
    config: GridConfig,
    nets: Sequence[str] | None = None,
    passes: int | None = None,
    progress: Callable[[str], None] | None = None,
) -> GridPlan:
    """Route the board as `copper` reads it: the nets named, or every net
    in more than one piece. Returns the new tracks and vias; changes
    nothing. A net it could not route, or could not clear of every other
    by the last pass, is left out and named with why."""
    router = _Router(copper, config, nets, progress)
    routes, failed = router.run(passes or config.passes)
    plan = GridPlan(log=router.log, unrouted=failed, routed=sorted(routes))
    for name in sorted(routes):
        net = router.nets[name]
        route = routes[name]
        for layer, width, pts in route.tracks:
            for a, b in pairwise(pts):
                start, end = _nm_point(a), _nm_point(b)
                if start != end:
                    plan.tracks.append(GridTrack(start, end, width, layer, name))
        for x, y, span in route.vias:
            size = net.micro_nm if span else net.via_nm
            plan.vias.append(GridVia(_nm_point((x, y)), *size, name, span))
    return plan


def _nm_point(p: tuple[float, float]) -> tuple[int, int]:
    return round(p[0] * 1e6), round(p[1] * 1e6)
