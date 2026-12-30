"""Which SMD pads are walled in: no route out of them reaches a via site or
any of their own net's copper.

A pad's free copper is the part of its layer a track of its net's width can
run through, keeping its net's clearance from every other net's copper and
from the board edge. It is walled in when that region, grown from the pad,
holds no spot a via of its net's size fits (clear of other nets' copper on
every layer) and touches none of its own net's copper. No router can then
connect it, whatever it is given.

The region is traced on a grid of _PX mm, in a window _WINDOW_MM round the
pad: a region that reaches the window's edge is open. Pads are drawn as
their full rectangle (a rounded corner as square), a custom pad as its
anchor and every shape it draws, a curved track as 16 straight pieces. A rule area that forbids tracks is an obstacle on its
layers, and one that forbids vias takes its spots out of the via sites.
The clearance rules of the board's .kicad_dru (kforge.model.dru) stand in
for the net classes' clearance wherever one matches the escaping track or
via and the copper it passes.
"""

from __future__ import annotations

import itertools
import math
from collections import deque
from dataclasses import dataclass, replace

from PIL import Image, ImageDraw

from kforge.model import Design, Land, Part
from kforge.model.ampacity import _rect, _track_points
from kforge.model.courtyard import _flatten_arc
from kforge.model.dru import Item, Rules
from kforge.model.vias import absolute_pad_center, absolute_point
from kforge.model.zones import _point_in_ring

_PX = 0.02  # mm a grid cell
_WINDOW_MM = 2.5  # how far round a pad its region is traced
_EDGE = "\0edge"  # the board edge, as an obstacle's net
_NO_TRACKS = "\0no tracks"  # a rule area that forbids tracks
_NO_VIAS = "\0no vias"  # a rule area that forbids vias


@dataclass(frozen=True)
class NetClass:
    track_mm: float
    clearance_mm: float
    via_mm: float
    name: str = "Default"


@dataclass(frozen=True)
class Walled:
    ref: str
    pad: str
    net: str
    layer: str
    area_mm2: float  # the free copper the pad's track could reach


@dataclass(frozen=True)
class _Shape:
    """Copper as an obstacle: a disc (x, y, r), a capsule (x0, y0, x1, y1, r)
    or a polygon ring, on some layers, with its bounding box."""

    net: str | None
    layers: frozenset[str]
    kind: str
    geom: tuple
    box: tuple[float, float, float, float]
    # What it is, as a .kicad_dru condition names it, and the reference of
    # the footprint it belongs to.
    item: str = ""
    owner: str | None = None
    # Which of its footprint's pads it is part of: a custom pad is several
    # shapes, and none of them is other copper to the rest.
    pad: int | None = None


def _box(points, r: float) -> tuple[float, float, float, float]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r)


def _copper_of(layers: tuple[str, ...], copper: tuple[str, ...]) -> frozenset[str]:
    """The copper layers a layer list as KiCad writes it names."""
    out: set[str] = set()
    for layer in layers:
        if layer == "*.Cu":
            out.update(copper)
        elif layer == "F&B.Cu":
            out.update(("F.Cu", "B.Cu"))
        elif layer in copper:
            out.add(layer)
    return frozenset(out)


def _land_layers(land: Land, part: Part, copper: tuple[str, ...]) -> frozenset[str]:
    if land.layers:
        return _copper_of(land.layers, copper)
    if land.drill_mm:
        return frozenset(copper)
    return frozenset({"B.Cu" if part.side == "B" else "F.Cu"})


def _land_shape(part: Part, land: Land, layers: frozenset[str]) -> _Shape:
    x, y = absolute_pad_center(part, land)
    hx, hy = land.size_x_mm / 2, land.size_y_mm / 2
    net = None if land.pad_type == "np_thru_hole" else land.net
    if land.shape == "circle" or (land.pad_type == "np_thru_hole" and hx == hy):
        r = max(hx, hy)
        return _Shape(net, layers, "disc", (x, y, r), _box([(x, y)], r))
    rad = math.radians(land.rotation_deg)
    ux, uy = math.cos(rad), -math.sin(rad)  # the pad's own x axis on the board
    if land.shape == "oval":
        along, r = (hx - hy, hy) if hx >= hy else (hy - hx, hx)
        dx, dy = (ux, uy) if hx >= hy else (-uy, ux)
        ends = [(x - dx * along, y - dy * along), (x + dx * along, y + dy * along)]
        return _Shape(net, layers, "capsule", (*ends[0], *ends[1], r), _box(ends, r))
    ring = _rect(x, y, ux, uy, hx, hy)
    return _Shape(net, layers, "poly", ring, _box(ring, 0.0))


def _drawn_shapes(part: Part, land: Land, layers: frozenset[str]) -> list[_Shape]:
    """What a custom pad draws round its anchor, on the board."""
    x, y = absolute_pad_center(part, land)
    rad = math.radians(land.rotation_deg)
    ux, uy = math.cos(rad), -math.sin(rad)  # the pad's own x axis on the board
    out = []
    for d in land.drawn:
        pts = [(x + px * ux - py * uy, y + px * uy + py * ux) for px, py in d.points]
        if d.filled and len(pts) > 3:
            ring = tuple(pts[:-1])
            out.append(_Shape(land.net, layers, "poly", ring, _box(ring, 0.0)))
        r = d.width_mm / 2
        if r > 0:
            for a, b in itertools.pairwise(pts):
                box = _box([a, b], r)
                out.append(_Shape(land.net, layers, "capsule", (*a, *b, r), box))
    return out


def _pad_shapes(part: Part, n: int, layers: frozenset[str], land: Land) -> list[_Shape]:
    """All of a pad's copper, as pad `n` of its footprint."""
    shapes = [_land_shape(part, land, layers), *_drawn_shapes(part, land, layers)]
    return [replace(s, item="Pad", owner=part.ref, pad=n) for s in shapes]


def _shapes(design: Design) -> list[_Shape]:
    copper = design.stackup.copper_layers or ("F.Cu", "B.Cu")
    out: list[_Shape] = []
    for t in design.tracks:
        r = t.width_mm / 2
        for (x0, y0), (x1, y1) in itertools.pairwise(_track_points(t)):
            out.append(
                _Shape(
                    t.net,
                    frozenset({t.layer}),
                    "capsule",
                    (x0, y0, x1, y1, r),
                    _box([(x0, y0), (x1, y1)], r),
                    "Track",
                )
            )
    for v in design.vias:
        if (
            v.kind == "through"
            or v.top_layer not in copper
            or v.bottom_layer not in copper
        ):
            span = frozenset(copper)
        else:
            i, j = sorted((copper.index(v.top_layer), copper.index(v.bottom_layer)))
            span = frozenset(copper[i : j + 1])
        r = (v.size_mm or v.drill_mm) / 2
        out.append(
            _Shape(
                v.net,
                span,
                "disc",
                (v.x_mm, v.y_mm, r),
                _box([(v.x_mm, v.y_mm)], r),
                "Via",
            )
        )
    for z in design.zones:
        if z.net:
            out.append(
                _Shape(
                    z.net,
                    frozenset({z.layer}),
                    "poly",
                    z.points,
                    _box(z.points, 0.0),
                    "Zone",
                )
            )
    for part in design.parts.values():
        for n, land in enumerate(part.lands):
            layers = _land_layers(land, part, copper)
            if land.pad_type == "np_thru_hole":
                layers = frozenset(copper)
            if layers:
                out += _pad_shapes(part, n, layers, land)
    for area in design.rule_areas:
        layers = _copper_of(area.layers, copper)
        for what, marker in (("tracks", _NO_TRACKS), ("vias", _NO_VIAS)):
            if what in area.forbids and layers:
                box = _box(area.points, 0.0)
                out.append(_Shape(marker, layers, "poly", area.points, box))
    edges = [(s.x1_mm, s.y1_mm, s.x2_mm, s.y2_mm) for s in design.edge_segments]
    for a in design.edge_arcs:
        edges += _flatten_arc(a)
    for x0, y0, x1, y1 in edges:
        out.append(
            _Shape(
                _EDGE,
                frozenset(copper),
                "capsule",
                (x0, y0, x1, y1, 0.0),
                _box([(x0, y0), (x1, y1)], 0.0),
            )
        )
    return out


class _Canvas:
    """A one-bit picture of a window of the board, _PX mm a cell."""

    def __init__(self, x0: float, y0: float, w: int, h: int):
        self.x0, self.y0, self.w, self.h = x0, y0, w, h
        self.image = Image.new("1", (w, h), 0)
        self.draw = ImageDraw.Draw(self.image)

    def _px(self, x: float, y: float) -> tuple[float, float]:
        return ((x - self.x0) / _PX, (y - self.y0) / _PX)

    def disc(self, x: float, y: float, r: float) -> None:
        if r <= 0:
            return
        cx, cy = self._px(x, y)
        rp = r / _PX
        self.draw.ellipse((cx - rp, cy - rp, cx + rp, cy + rp), fill=1)

    def capsule(self, x0, y0, x1, y1, r: float) -> None:
        self.disc(x0, y0, r)
        self.disc(x1, y1, r)
        length = math.hypot(x1 - x0, y1 - y0)
        if length == 0 or r <= 0:
            return
        nx, ny = -(y1 - y0) / length * r, (x1 - x0) / length * r
        self.draw.polygon(
            [
                self._px(x0 + nx, y0 + ny),
                self._px(x1 + nx, y1 + ny),
                self._px(x1 - nx, y1 - ny),
                self._px(x0 - nx, y0 - ny),
            ],
            fill=1,
        )

    def near(self, x0, y0, x1, y1, margin: float) -> bool:
        """Whether a segment's box comes within `margin` of the window."""
        right = self.x0 + self.w * _PX
        bottom = self.y0 + self.h * _PX
        return not (
            max(x0, x1) < self.x0 - margin
            or min(x0, x1) > right + margin
            or max(y0, y1) < self.y0 - margin
            or min(y0, y1) > bottom + margin
        )

    def shape(self, s: _Shape, grow: float) -> None:
        if s.kind == "disc":
            x, y, r = s.geom
            self.disc(x, y, r + grow)
        elif s.kind == "capsule":
            x0, y0, x1, y1, r = s.geom
            self.capsule(x0, y0, x1, y1, r + grow)
        else:
            ring = list(s.geom)
            if len(ring) >= 3:
                self.draw.polygon([self._px(x, y) for x, y in ring], fill=1)
            if grow > 0:
                for (ax, ay), (bx, by) in zip(ring, ring[1:] + ring[:1], strict=True):
                    if self.near(ax, ay, bx, by, grow):
                        self.capsule(ax, ay, bx, by, grow)

    def bits(self) -> bytes:
        """One byte a cell, non-zero where something was drawn."""
        return self.image.convert("L").tobytes()


_CELL_MM = 2.0


class _Index:
    """Shapes bucketed by a coarse grid, so a window finds its own fast."""

    def __init__(self, shapes: list[_Shape]):
        self.shapes = shapes
        self.cells: dict[tuple[int, int], list[int]] = {}
        for n, s in enumerate(shapes):
            for key in self._keys(s.box):
                self.cells.setdefault(key, []).append(n)

    @staticmethod
    def _keys(box):
        i0, j0 = math.floor(box[0] / _CELL_MM), math.floor(box[1] / _CELL_MM)
        i1, j1 = math.floor(box[2] / _CELL_MM), math.floor(box[3] / _CELL_MM)
        return [(i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)]

    def near(self, box) -> list[_Shape]:
        found: set[int] = set()
        for key in self._keys(box):
            found.update(self.cells.get(key, ()))
        return [self.shapes[n] for n in sorted(found)]


def _overlaps(box, window) -> bool:
    return not (
        box[2] < window[0]
        or box[0] > window[2]
        or box[3] < window[1]
        or box[1] > window[3]
    )


def walled_pads(
    design: Design,
    classes: dict[str, NetClass],
    edge_clearance_mm: float,
    rules: Rules | None = None,
) -> tuple[int, list[Walled]]:
    """How many SMD pads on nets of two or more pads were checked, and those
    whose free copper reaches no via site and none of their net's copper.
    `classes` gives each net's track, clearance and via; a net it does not
    name is not checked. `rules` are the board's .kicad_dru clearance
    rules."""
    shapes = _Index(_shapes(design))
    copper = design.stackup.copper_layers or ("F.Cu", "B.Cu")
    pads_on: dict[str, int] = {}
    for part in design.parts.values():
        for land in part.lands:
            if land.net:
                pads_on[land.net] = pads_on.get(land.net, 0) + 1
    clearance = {net: c.clearance_mm for net, c in classes.items()}
    out: list[Walled] = []
    checked = 0
    for part in sorted(design.parts.values(), key=lambda p: p.ref):
        for n, land in enumerate(part.lands):
            net = land.net
            if (
                land.pad_type != "smd"
                or not net
                or net.startswith("unconnected-")
                or pads_on.get(net, 0) < 2
                or net not in classes
            ):
                continue
            layers = _land_layers(land, part, copper)
            if len(layers) != 1:
                continue
            (layer,) = layers
            checked += 1
            found = _walled(
                part,
                n,
                land,
                layer,
                classes[net],
                clearance,
                edge_clearance_mm,
                shapes,
                copper,
                _Gap(classes, rules or Rules([])),
            )
            if found is not None:
                out.append(Walled(part.ref, land.number, net, layer, found))
    return checked, out


def _seg_distance(px, py, x0, y0, x1, y1) -> float:
    dx, dy = x1 - x0, y1 - y0
    length = dx * dx + dy * dy
    t = 0.0 if length == 0 else ((px - x0) * dx + (py - y0) * dy) / length
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (x0 + t * dx), py - (y0 + t * dy))


def _same_pad(s: _Shape, me: _Shape) -> bool:
    """Whether a shape is part of the pad `me` is, or lies exactly on it: a
    footprint may stack two pads on one spot, which joins neither to
    anything."""
    return s.geom == me.geom or (
        s.pad is not None and (s.owner, s.pad) == (me.owner, me.pad)
    )


def _touched(me: _Shape, net: str, layer: str, near: list[_Shape]) -> bool:
    """Whether its own net's track, via or fill covers the pad's centre: the
    common case on a routed board, settled without drawing anything."""
    x, y = (me.box[0] + me.box[2]) / 2, (me.box[1] + me.box[3]) / 2
    for s in near:
        if s.net != net or layer not in s.layers or _same_pad(s, me):
            continue
        if s.kind == "disc" and math.hypot(x - s.geom[0], y - s.geom[1]) <= s.geom[2]:
            return True
        if s.kind == "capsule" and _seg_distance(x, y, *s.geom[:4]) <= s.geom[4]:
            return True
        if s.kind == "poly" and _point_in_ring(x, y, s.geom):
            return True
    return False


class _Gap:
    """The clearance between the escaping track or via of a net and one
    obstacle: a .kicad_dru rule's where one matches, else the larger of the
    two nets' classes."""

    def __init__(self, classes: dict[str, NetClass], rules: Rules):
        self.classes, self.rules = classes, rules

    def _netclass(self, net: str | None) -> str | None:
        c = self.classes.get(net) if net else None
        return c.name if c else ("Default" if net else None)

    def __call__(self, kind: str, net: str, s: _Shape, layer: str) -> float:
        mine = self.classes[net].clearance_mm
        theirs = self.classes.get(s.net)
        fallback = max(mine, theirs.clearance_mm if theirs else 0.0)
        if not self.rules:
            return fallback
        a = Item(kind, net, self._netclass(net))
        b = Item(s.item, s.net, self._netclass(s.net), s.owner)
        rule = self.rules.clearance(a, b, layer)
        return fallback if rule is None else rule


def _walled(
    part, n, land, layer, nc: NetClass, clearance, edge_mm, shapes, copper, gap_of=None
):
    """The area of the pad's free copper when it is walled in, else None."""
    whole = _pad_shapes(part, n, frozenset({layer}), land)
    me = whole[0]
    if _touched(me, land.net, layer, shapes.near(me.box)):
        return None
    reach = _WINDOW_MM + max(land.size_x_mm, land.size_y_mm)
    box = me.box
    if len(whole) > 1:
        box = _box([p for s in whole for p in (s.box[:2], s.box[2:])], 0.0)
        reach = _WINDOW_MM + max(box[2] - box[0], box[3] - box[1])
    cx = (box[0] + box[2]) / 2
    cy = (box[1] + box[3]) / 2
    window = (cx - reach, cy - reach, cx + reach, cy + reach)
    size = math.ceil(2 * reach / _PX)
    route = _Canvas(window[0], window[1], size, size)
    via = _Canvas(window[0], window[1], size, size)
    own = _Canvas(window[0], window[1], size, size)
    seed = _Canvas(window[0], window[1], size, size)
    for s in whole:
        seed.shape(s, 0.0)
    grown = (window[0] - 2, window[1] - 2, window[2] + 2, window[3] + 2)
    for s in shapes.near(grown):
        if not _overlaps(s.box, grown):
            continue
        if s.net == _NO_TRACKS:
            if layer in s.layers:
                route.shape(s, nc.track_mm / 2)
            continue
        if s.net == _NO_VIAS:
            via.shape(s, nc.via_mm / 2)
            continue
        if s.net == land.net:
            if layer in s.layers and not _same_pad(s, me):
                own.shape(s, 0.0)
            continue
        if s.net == _EDGE:
            track_gap = via_gap = edge_mm
        elif gap_of is None:
            track_gap = via_gap = max(nc.clearance_mm, clearance.get(s.net, 0.0))
        else:
            track_gap = gap_of("Track", land.net, s, layer)
            # A via spans every layer: the largest gap any of them asks.
            via_gap = max(
                (gap_of("Via", land.net, s, other) for other in sorted(s.layers)),
                default=0.0,
            )
        if layer in s.layers:
            route.shape(s, track_gap + nc.track_mm / 2)
        if s.layers & set(copper):
            via.shape(s, via_gap + nc.via_mm / 2)
    blocked, no_via, mine, start = route.bits(), via.bits(), own.bits(), seed.bits()
    seen = bytearray(size * size)
    queue: deque[int] = deque()
    left, top, right, bottom = seed.image.getbbox() or (0, 0, 0, 0)
    for i in (y * size + x for y in range(top, bottom) for x in range(left, right)):
        if start[i] and mine[i]:
            return None  # its own net's copper already touches it
        if start[i] and not blocked[i]:
            seen[i] = 1
            queue.append(i)
    count = 0
    while queue:
        i = queue.popleft()
        count += 1
        if mine[i] or not no_via[i]:
            return None
        y, x = divmod(i, size)
        if x in (0, size - 1) or y in (0, size - 1):
            return None
        for j in (i - 1, i + 1, i - size, i + size):
            if not seen[j] and not blocked[j]:
                seen[j] = 1
                queue.append(j)
    return count * _PX * _PX


@dataclass(frozen=True)
class EscapeSupply:
    """How many via sites a fine-pitch part has round it, against how many
    of its nets need one."""

    ref: str
    pitch_mm: float
    signal_nets: int
    sites: int  # free spots a via fits
    in_use: int  # vias of its signal nets already within reach

    @property
    def ratio(self) -> float:
        have = self.sites + self.in_use
        return have / self.signal_nets if self.signal_nets else math.inf


def _pitch(part: Part) -> float:
    """The closest two pad centres come, pads drawn on one spot (a USB-C
    receptacle's paired pins) apart."""
    centres = [absolute_pad_center(part, land) for land in part.lands]
    gaps = (math.dist(a, b) for a, b in itertools.combinations(centres, 2))
    return min((g for g in gaps if g > 0.01), default=math.inf)


def escape_supply(
    design: Design,
    via: NetClass,
    edge_clearance_mm: float,
    reach_mm: float = 1.0,
    max_pitch_mm: float = 0.5,
    min_pads: int = 8,
) -> list[EscapeSupply]:
    """For each part of `min_pads` pads or more at `max_pitch_mm` pitch or
    finer: its signal nets (nets of two pads or more, none of them planes
    with a declared zone), and how many vias of `via`'s size fit within
    `reach_mm` of its courtyard, packed greedily a via plus a clearance
    apart, each clear of all copper on every layer, rule areas that forbid
    vias, and the board edge."""
    copper = design.stackup.copper_layers or ("F.Cu", "B.Cu")
    shapes = _Index(_shapes(design))
    pads_on: dict[str, int] = {}
    for part in design.parts.values():
        for land in part.lands:
            if land.net:
                pads_on[land.net] = pads_on.get(land.net, 0) + 1
    planes = {z.net for z in design.zone_outlines if z.net and not z.is_keepout}
    out = []
    for part in sorted(design.parts.values(), key=lambda p: p.ref):
        if len(part.lands) < min_pads:
            continue
        pitch = _pitch(part)
        if pitch > max_pitch_mm + 1e-6:
            continue
        nets = {
            land.net
            for land in part.lands
            if land.net
            and not land.net.startswith("unconnected-")
            and pads_on.get(land.net, 0) >= 2
            and land.net not in planes
        }
        out.append(
            EscapeSupply(
                part.ref,
                pitch,
                len(nets),
                _sites(part, via, edge_clearance_mm, reach_mm, shapes, copper),
                sum(
                    1
                    for v in design.vias
                    if v.net in nets
                    and _box_distance(_courtyard_box(part), v.x_mm, v.y_mm) <= reach_mm
                ),
            )
        )
    return out


def _courtyard_box(part: Part) -> tuple[float, float, float, float]:
    pts = [absolute_point(part, x, y) for line in part.courtyard for x, y in line]
    pts = pts or [absolute_pad_center(part, land) for land in part.lands]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _box_distance(box, x: float, y: float) -> float:
    dx = max(box[0] - x, 0.0, x - box[2])
    dy = max(box[1] - y, 0.0, y - box[3])
    return math.hypot(dx, dy)


def _sites(part, nc: NetClass, edge_mm, reach_mm, shapes, copper) -> int:
    box = _courtyard_box(part)
    x0, y0, x1, y1 = box
    window = (x0 - reach_mm, y0 - reach_mm, x1 + reach_mm, y1 + reach_mm)
    w = math.ceil((window[2] - window[0]) / _PX)
    h = math.ceil((window[3] - window[1]) / _PX)
    canvas = _Canvas(window[0], window[1], w, h)
    grown = (window[0] - 2, window[1] - 2, window[2] + 2, window[3] + 2)
    for s in shapes.near(grown):
        if not _overlaps(s.box, grown) or s.net == _NO_TRACKS:
            continue
        if s.net == _NO_VIAS:
            canvas.shape(s, nc.via_mm / 2)
        elif s.layers & set(copper):
            gap = edge_mm if s.net == _EDGE else nc.clearance_mm
            canvas.shape(s, gap + nc.via_mm / 2)
    blocked = canvas.bits()
    spacing = nc.via_mm + nc.clearance_mm
    cell = max(1, math.ceil(spacing / _PX))
    taken: dict[tuple[int, int], list[tuple[float, float]]] = {}
    count = 0
    for j in range(h):
        y = window[1] + (j + 0.5) * _PX
        for i in range(w):
            if blocked[j * w + i]:
                continue
            x = window[0] + (i + 0.5) * _PX
            if _box_distance(box, x, y) > reach_mm:
                continue
            ci, cj = i // cell, j // cell
            if any(
                math.dist((x, y), q) < spacing
                for a in (ci - 1, ci, ci + 1)
                for b in (cj - 1, cj, cj + 1)
                for q in taken.get((a, b), ())
            ):
                continue
            taken.setdefault((ci, cj), []).append((x, y))
            count += 1
    return count
