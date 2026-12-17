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
their full rectangle (a rounded corner as square), a curved track as 16
straight pieces. A rule area that forbids tracks is an obstacle on its
layers, and one that forbids vias takes its spots out of the via sites. A
.kicad_dru's custom rules are not read.
"""

from __future__ import annotations

import itertools
import math
from collections import deque
from dataclasses import dataclass

from PIL import Image, ImageDraw

from kforge.model import Design, Land, Part
from kforge.model.ampacity import _rect, _track_points
from kforge.model.courtyard import _flatten_arc
from kforge.model.vias import absolute_pad_center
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
                v.net, span, "disc", (v.x_mm, v.y_mm, r), _box([(v.x_mm, v.y_mm)], r)
            )
        )
    for z in design.zones:
        if z.net:
            out.append(
                _Shape(
                    z.net, frozenset({z.layer}), "poly", z.points, _box(z.points, 0.0)
                )
            )
    for part in design.parts.values():
        for land in part.lands:
            layers = _land_layers(land, part, copper)
            if land.pad_type == "np_thru_hole":
                layers = frozenset(copper)
            if layers:
                out.append(_land_shape(part, land, layers))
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
    design: Design, classes: dict[str, NetClass], edge_clearance_mm: float
) -> tuple[int, list[Walled]]:
    """How many SMD pads on nets of two or more pads were checked, and those
    whose free copper reaches no via site and none of their net's copper.
    `classes` gives each net's track, clearance and via; a net it does not
    name is not checked."""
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
        for land in part.lands:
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
                land,
                layer,
                classes[net],
                clearance,
                edge_clearance_mm,
                shapes,
                copper,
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


def _touched(me: _Shape, net: str, layer: str, near: list[_Shape]) -> bool:
    """Whether its own net's track, via or fill covers the pad's centre: the
    common case on a routed board, settled without drawing anything."""
    x, y = (me.box[0] + me.box[2]) / 2, (me.box[1] + me.box[3]) / 2
    for s in near:
        if s.net != net or layer not in s.layers or s.geom == me.geom:
            continue
        if s.kind == "disc" and math.hypot(x - s.geom[0], y - s.geom[1]) <= s.geom[2]:
            return True
        if s.kind == "capsule" and _seg_distance(x, y, *s.geom[:4]) <= s.geom[4]:
            return True
        if s.kind == "poly" and _point_in_ring(x, y, s.geom):
            return True
    return False


def _walled(part, land, layer, nc: NetClass, clearance, edge_mm, shapes, copper):
    """The area of the pad's free copper when it is walled in, else None."""
    me = _land_shape(part, land, frozenset({layer}))
    if _touched(me, land.net, layer, shapes.near(me.box)):
        return None
    reach = _WINDOW_MM + max(land.size_x_mm, land.size_y_mm)
    cx = (me.box[0] + me.box[2]) / 2
    cy = (me.box[1] + me.box[3]) / 2
    window = (cx - reach, cy - reach, cx + reach, cy + reach)
    size = math.ceil(2 * reach / _PX)
    route = _Canvas(window[0], window[1], size, size)
    via = _Canvas(window[0], window[1], size, size)
    own = _Canvas(window[0], window[1], size, size)
    seed = _Canvas(window[0], window[1], size, size)
    seed.shape(me, 0.0)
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
            if layer in s.layers and s.geom != me.geom:
                own.shape(s, 0.0)
            continue
        gap = (
            edge_mm
            if s.net == _EDGE
            else max(nc.clearance_mm, clearance.get(s.net, 0.0))
        )
        if layer in s.layers:
            route.shape(s, gap + nc.track_mm / 2)
        if s.layers & set(copper):
            via.shape(s, gap + nc.via_mm / 2)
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
