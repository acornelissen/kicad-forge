"""Which of a net's copper is joined, as KiCad's connectivity finds it.

KiCad's DRC reports a net's missing connections (unconnected_items) from
its ratsnest, and which of two equally near items it names changes from
run to run. kforge reads the joins itself, from the board file, so a step
that acts on them does the same thing every run. Re-implemented from
pcbnew/connectivity/connectivity_algo.cpp (CN_VISITOR, SearchClusters),
connectivity_items.cpp (CN_LIST::Add) and connectivity_data.cpp (which
clusters the ratsnest takes), not copied:

  * The items are the net's pads, tracks, arcs, vias and board drawings
    on copper, and each island of a board zone's saved fill on each of
    its copper layers (each (filled_polygon ...), already fractured).
  * Two items join where their copper touches on a copper layer both are
    on. A pad or via that drops its copper on a layer where nothing
    connects (UNCONNECTED_LAYER_MODE) is only its hole there.
  * An item joins a fill island on the island's layer where its copper
    touches the island; a pad or via with all its copper.
  * Two islands of the net on one layer join where a corner of either
    lies inside the other.
  * A footprint whose duplicate pad numbers are jumpers joins those pads.
  * A cluster that is one fill island and nothing else (an island the
    fill kept) is no part of the ratsnest, so no missing connection.

Shapes are kforge.board.clearance's, collided at no clearance as KiCad's
SHAPE::Collide answers, but for two arcs, where one is taken as 32
chords.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, field

from kforge import ForgeError
from kforge.board.clearance import (
    Arc,
    Box,
    Circle,
    Copper,
    Item,
    Poly,
    Rect,
    Seg,
    Shape,
    _arc_point,
    _arc_seg,
    _boxes_meet,
    _edges,
    _inside,
    _point_sq,
    _rescale,
    _seg_sq,
    collide,
    collide_circle,
)
from kforge.board.copper import _on, _unconnected_mode
from kforge.sexpr import Node

Point = tuple[int, int]

_CELL = 1_000_000  # nm: the grid items and fill edges are found in
_CHORDS = 32  # an arc taken as this many chords against another arc


@dataclass(eq=False)
class Island:
    """One island of a zone's fill on one layer."""

    zone: str  # the zone's uuid
    layer: str
    ring: list[Point]
    box: Box = (0, 0, 0, 0)
    _bands: dict[int, list[tuple[Point, Point]]] = field(default_factory=dict)
    _cells: dict[tuple[int, int], list[tuple[Point, Point]]] = field(
        default_factory=dict
    )

    def __post_init__(self) -> None:
        xs = [p[0] for p in self.ring]
        ys = [p[1] for p in self.ring]
        self.box = (min(xs), min(ys), max(xs), max(ys))
        for e in _edges(self.ring):
            (x0, y0), (x1, y1) = e
            for b in range(min(y0, y1) // _CELL, max(y0, y1) // _CELL + 1):
                self._bands.setdefault(b, []).append(e)
            for cell in _cells((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))):
                self._cells.setdefault(cell, []).append(e)

    def contains(self, p: Point) -> bool:
        """SHAPE_LINE_CHAIN::PointInside, as clearance._inside casts it,
        over only the edges that can cross p's row."""
        inside = False
        for p1, p2 in self._bands.get(p[1] // _CELL, []):
            dy = p2[1] - p1[1]
            if dy == 0:
                continue
            d = _rescale(p2[0] - p1[0], p[1] - p1[1], dy)
            if ((p1[1] >= p[1]) != (p2[1] >= p[1])) and (p[0] - p1[0] < d):
                inside = not inside
        return inside

    def edges_near(self, box: Box) -> list[tuple[Point, Point]]:
        seen: dict[tuple[Point, Point], None] = {}
        for cell in _cells(box):
            for e in self._cells.get(cell, []):
                seen.setdefault(e, None)
        return list(seen)

    def touches(self, shape: Shape) -> bool:
        """SHAPE_POLY_SET::Collide at no clearance: the shape inside the
        island or reaching its edge."""
        box = shape.box()
        if not _boxes_meet(box, self.box):
            return False
        edges = self.edges_near(box)
        if isinstance(shape, Circle):
            r2 = shape.r * shape.r
            return self.contains(shape.c) or any(
                (d := _point_sq(a, b, shape.c)) == 0 or d < r2 for a, b in edges
            )
        if isinstance(shape, Seg):
            reach = shape.width // 2
            return self.contains(shape.a) or any(
                (d := _seg_sq(a, b, shape.a, shape.b)) == 0 or d < reach * reach
                for a, b in edges
            )
        if isinstance(shape, Arc):
            return self.contains(shape.start) or any(
                _arc_seg(shape, a, b, 0) for a, b in edges
            )
        pts = _outline(shape)
        return (
            self.contains(pts[0])
            or any(_inside(pts, p) for p in self.ring if _in_box(p, box))
            or any(_seg_sq(a, b, c, d) == 0 for a, b in edges for c, d in _edges(pts))
        )


@dataclass
class Cluster:
    """Copper of one net joined together."""

    net: str
    items: list[Item] = field(default_factory=list)
    islands: list[Island] = field(default_factory=list)

    @property
    def in_ratsnest(self) -> bool:
        """CONNECTIVITY_DATA::internalRecalculateRatsnest leaves out a
        cluster that is one fill island alone."""
        return bool(self.items) or len(self.islands) > 1


def clusters(copper: Copper, nets: list[str]) -> dict[str, list[Cluster]]:
    """Each net's clusters, in the order of their first item as the board
    file has it (islands after every item)."""
    return {net: _net_clusters(copper, net) for net in nets}


def _net_clusters(copper: Copper, net: str) -> list[Cluster]:
    board = copper.board
    order = board.order
    items = [
        i for i in copper.items
        if i.net == net and (i.kind in ("pad", "track", "arc", "via")
                             or (i.kind == "shape" and i.connected))
    ]  # fmt: skip
    islands = []
    for zone in board.root.all("zone"):
        if zone.first("keepout") is not None or board.net(zone) != net:
            continue
        lays = zone.first("layers") or zone.first("layer")
        names = lays.atoms() if lays is not None else []
        uuid = _uuid(zone)
        for layer in order:
            if _on(names, layer, order):
                for (ring,) in board.fill(zone, layer, f"{copper.pcb}: a zone"):
                    if len(ring) >= 3:
                        islands.append(Island(uuid, layer, list(ring)))
    n = len(items)
    parent = list(range(n + len(islands)))

    def join(i: int, j: int) -> None:
        a, b = _root(parent, i), _root(parent, j)
        parent[max(a, b)] = min(a, b)

    on = [_layers(i, order) for i in items]
    grid: dict[tuple[str, tuple[int, int]], list[int]] = {}
    for k, item in enumerate(items):
        for layer in on[k]:
            for cell in _cells(item.box):
                grid.setdefault((layer, cell), []).append(k)
    for k, item in enumerate(items):
        for layer in on[k]:
            near = {j for cell in _cells(item.box) for j in grid[(layer, cell)]}
            for j in sorted(near):
                if j <= k:
                    continue
                if _boxes_meet(item.box, items[j].box) and _touch_on(
                    item, items[j], layer
                ):
                    join(k, j)
    for a, b in _jumpers(items):
        join(a, b)
    for m, island in enumerate(islands):
        near = {
            j for cell in _cells(island.box)
            for j in grid.get((island.layer, cell), [])
        }  # fmt: skip
        for j in sorted(near):
            if any(island.touches(s) for s in _zone_shapes(items[j])):
                join(n + m, j)
    for m, a in enumerate(islands):
        for q in range(m + 1, len(islands)):
            b = islands[q]
            if b.layer == a.layer and _islands_meet(a, b):
                join(n + m, n + q)
    out: dict[int, Cluster] = {}
    for k in range(n + len(islands)):
        c = out.setdefault(_root(parent, k), Cluster(net))
        if k < n:
            c.items.append(items[k])
        else:
            c.islands.append(islands[k - n])
    return list(out.values())


def _layers(item: Item, order: list[str]) -> list[str]:
    """The copper layers the item is on (BOARD_ITEM::IsOnLayer), in the
    board's order: a pad's own layers, not every layer its hole pierces."""
    if item.kind == "pad" and item.source is not None:
        return [n for n in order if _on(item.source[1].layers, n, order)]
    return [n for n in order if n in item.layers]


def _conditional(item: Item, layer: str) -> bool:
    """PAD/PCB_VIA::ConditionallyFlashed: whether the item drops its
    copper on layer where nothing connects to it there."""
    if item.node is None or item.kind not in ("pad", "via"):
        return False
    mode, _ = _unconnected_mode(item.node)
    if mode == "keep_all":
        return False
    if mode == "remove_all":
        return True
    if item.kind == "via":
        lays = item.node.first("layers")
        ends = lays.atoms()[:2] if lays is not None else ["F.Cu", "B.Cu"]
    else:
        ends = ["F.Cu", "B.Cu"]
    return layer not in ends


def _shapes_on(item: Item, layer: str) -> list[Shape]:
    """GetEffectiveShape as ItemsTouchOnLayer asks it: a conditionally
    flashed pad or via is its hole alone."""
    if _conditional(item, layer):
        return [item.hole] if item.hole is not None else []
    return list(item.shapes)


def _zone_shapes(item: Item) -> list[Shape]:
    """What checkZoneItemConnection collides with a fill: a pad's or via's
    copper as if it always flashed; anything else as it is."""
    return list(item.shapes)


def _touch_on(a: Item, b: Item, layer: str) -> bool:
    return any(_touch(s, t) for s in _shapes_on(a, layer) for t in _shapes_on(b, layer))


def _touch(a: Shape, b: Shape) -> bool:
    """SHAPE::Collide at no clearance, for the shapes items have."""
    if not _boxes_meet(a.box(), b.box()):
        return False
    if isinstance(a, Circle):
        return collide_circle(a, b, 0)
    if isinstance(b, Circle):
        return collide_circle(b, a, 0)
    if isinstance(a, Seg):
        return collide(a, b, 0)
    if isinstance(b, Seg):
        return collide(b, a, 0, first=False)
    if isinstance(a, Arc) and isinstance(b, Arc):
        return any(_arc_seg(a, p, q, b.width // 2) for p, q in _chords(b)) or any(
            _arc_point(a, p, b.width // 2) for p in (b.start, b.end)
        )
    if isinstance(a, Arc) or isinstance(b, Arc):
        arc, other = (a, b) if isinstance(a, Arc) else (b, a)
        assert isinstance(arc, Arc)
        pts = _outline(other)
        return _inside(pts, arc.start) or any(
            _arc_seg(arc, p, q, 0) for p, q in _edges(pts)
        )
    pa, pb = _outline(a), _outline(b)
    return (
        _inside(pb, pa[0])
        or _inside(pa, pb[0])
        or any(_seg_sq(p, q, r, s) == 0 for p, q in _edges(pa) for r, s in _edges(pb))
    )


def _outline(shape: Shape) -> list[Point]:
    if isinstance(shape, Rect):
        x0, y0, x1, y1 = shape.box()
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if isinstance(shape, Poly):
        return list(shape.pts)
    raise TypeError(shape)


def _chords(arc: Arc) -> list[tuple[Point, Point]]:
    c, r = arc.centre, arc.radius
    a0 = math.atan2(arc.start[1] - c[1], arc.start[0] - c[0])
    a1 = math.atan2(arc.end[1] - c[1], arc.end[0] - c[0])
    am = math.atan2(arc.mid[1] - c[1], arc.mid[0] - c[0])
    sweep = (a1 - a0) % (2 * math.pi) or 2 * math.pi
    if (am - a0) % (2 * math.pi) > sweep:  # the mid lies the other way round
        sweep -= 2 * math.pi
    pts = [
        (
            round(c[0] + r * math.cos(a0 + sweep * k / _CHORDS)),
            round(c[1] + r * math.sin(a0 + sweep * k / _CHORDS)),
        )
        for k in range(_CHORDS + 1)
    ]
    pts[0], pts[-1] = arc.start, arc.end
    return list(itertools.pairwise(pts))


def _islands_meet(a: Island, b: Island) -> bool:
    """checkZoneZoneConnection: a corner of either inside the other."""
    if not _boxes_meet(a.box, b.box):
        return False
    return any(b.contains(p) for p in a.ring if _in_box(p, b.box)) or any(
        a.contains(p) for p in b.ring if _in_box(p, a.box)
    )


def _jumpers(items: list[Item]) -> list[tuple[int, int]]:
    """CN_CONNECTIVITY_ALGO::updateJumperPads: pads of one footprint
    joined as jumpers. A footprint's jumper pad groups kforge does not
    read, and refuses."""
    by_fp: dict[int, dict[str, list[int]]] = {}
    for k, item in enumerate(items):
        if item.kind == "pad" and item.source is not None:
            fp, pad = item.source
            by_fp.setdefault(id(fp), {}).setdefault(pad.number, []).append(k)
    out = []
    seen: set[int] = set()
    for item in items:
        if item.kind != "pad" or item.source is None or id(item.source[0]) in seen:
            continue
        fp = item.source[0]
        seen.add(id(fp))
        node: Node = fp.node
        groups = node.first("jumper_pad_groups")
        if groups is not None and groups.items:
            raise ForgeError(
                f"{fp.ref} joins pads as jumper pad groups, which kforge does "
                "not read; stitch it by hand"
            )
        dup = node.first("duplicate_pad_numbers_are_jumpers")
        if dup is not None and dup.atoms()[:1] == ["yes"]:
            for ks in by_fp[id(fp)].values():
                out += [(ks[0], k) for k in ks[1:]]
    return out


def _root(parent: list[int], i: int) -> int:
    """The union-find root of i."""
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def _cells(box: Box):
    for gx in range(box[0] // _CELL, box[2] // _CELL + 1):
        for gy in range(box[1] // _CELL, box[3] // _CELL + 1):
            yield gx, gy


def _in_box(p: Point, box: Box) -> bool:
    return box[0] <= p[0] <= box[2] and box[1] <= p[1] <= box[3]


def _uuid(node: Node) -> str:
    u = node.first("uuid") or node.first("tstamp")
    return u.atom() if u is not None and u.atoms() else ""


# --- KiCad's DRC as a cross-check -------------------------------------------


def check_against_drc(found: dict[str, list[Cluster]], report: dict, cap: int) -> None:
    """Refuse when KiCad's DRC and kforge disagree on which copper of the
    nets is joined in a way that is not just DRC naming another item of
    the same clusters. DRC reports one missing connection for each
    cluster in a net's ratsnest but one, each naming an item of two
    clusters (a zone by the zone alone, not its island). So, net by net:
    as many missing connections as kforge finds clusters less one (at
    most, where the report reached its cap of `cap`), and no two items
    DRC names, of whatever connections, joined already in kforge's
    reading (a self-join or a loop)."""
    capped = len(report.get("unconnected_items", [])) >= cap
    where: dict[str, tuple[str, int]] = {}
    zones: dict[str, set[str]] = {}
    for net, cs in found.items():
        for k, c in enumerate(cs):
            for item in c.items:
                if item.uuid:
                    where[item.uuid] = (net, k)
            for island in c.islands:
                zones.setdefault(net, set()).add(island.zone)
    edges: dict[str, list[list[dict]]] = {net: [] for net in found}
    for v in report.get("unconnected_items", []):
        ends = v.get("items", [])
        # A description names the item's net in brackets: "Pad 2 [GND] of
        # R2 on F.Cu". Matched whole, so a net name may hold a bracket.
        for net in found:
            if any(f"[{net}]" in e.get("description", "") for e in ends):
                edges[net].append(ends)
    for net, cs in found.items():
        want = max(0, sum(1 for c in cs if c.in_ratsnest) - 1)
        got = len(edges[net])
        if got > want or (got < want and not capped):
            raise ForgeError(
                f"stitch: KiCad's DRC finds {got} missing connection(s) on {net}, "
                f"kforge {want}; kforge does not read this board's connections "
                "as KiCad does, so it will not guess which copper to stitch"
            )
        parent = list(range(len(cs)))
        for ends in edges[net]:
            at = []
            for e in ends:
                desc = e.get("description", "")
                if desc.startswith("Zone"):
                    if e.get("uuid") not in zones.get(net, set()):
                        raise ForgeError(
                            f"stitch: KiCad's DRC names {desc!r}, a zone kforge "
                            f"finds no fill of on {net}"
                        )
                    continue
                hit = where.get(e.get("uuid", ""))
                if hit is None or hit[0] != net:
                    raise ForgeError(
                        f"stitch: KiCad's DRC names {desc!r}, which kforge does "
                        f"not find on {net}"
                    )
                at.append(hit[1])
            if len(at) == 2:
                a, b = _root(parent, at[0]), _root(parent, at[1])
                if a == b:
                    names = " and ".join(repr(e.get("description", "")) for e in ends)
                    raise ForgeError(
                        f"stitch: KiCad's DRC finds {names} unconnected; kforge "
                        "finds them joined, so it does not read this board's "
                        "connections as KiCad does"
                    )
                parent[a] = b
