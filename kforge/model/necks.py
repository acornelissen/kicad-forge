"""Where KiCad's connection_width finding is: a port of the neck search in
KiCad 10's pcbnew/drc/drc_test_provider_connection_width.cpp (POLYGON_TEST),
whose position kicad-cli's DRC report leaves out.

KiCad merges a net's copper on one layer (zone fill, tracks, vias, pads)
into one polygon, fractures it into single outlines, and looks at each
concave vertex for another vertex closer than the minimum width. A pair is
a neck when the copper on each side of the cut between them reaches the
limit away in both x and y ("substantial"), so a sharp corner or a thin tip
is not one. The neck's position is the pair's midpoint. Each vertex in a
pair, and its neighbours, is in no other pair; so where two candidates are
equally near (two vertices at one point, where a fracture joins a hole),
which one is taken decides what else is found, and is taken as KiCad takes
it, in the order of its z-order list (libs/kimath vertex_set.h, .cpp).

Pure geometry on integer coordinates (KiCad's nanometres, y down), so it
runs anywhere; kforge.board's copper mode supplies the outlines.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Point = tuple[int, int]


@dataclass(frozen=True)
class Neck:
    a: Point
    b: Point

    @property
    def width(self) -> float:
        return math.dist(self.a, self.b)

    @property
    def at(self) -> tuple[float, float]:
        return ((self.a[0] + self.b[0]) / 2, (self.a[1] + self.b[1]) / 2)


class _Outline:
    """One fractured outline as KiCad's VERTEX_SET lists it: wound one way,
    exact repeats dropped, each vertex keeping its index in the chain, and
    the vertices also in z-order (Morton code over the chain's box, then x,
    y and index: VERTEX::zSort), which decides which of two equally near
    vertices a kink pairs with, and where a walk round the outline goes on
    at a point two vertices share."""

    def __init__(self, chain: list[Point]):
        n = len(chain)
        wind = sum(
            (chain[(i + 1) % n][0] - chain[i][0])
            * (chain[(i + 1) % n][1] + chain[i][1])
            for i in range(n)
        )
        order = range(n - 1, -1, -1) if wind > 0 else range(n)
        self.pts: list[Point] = []
        self.idx: list[int] = []
        for i in order:
            if not self.pts or chain[i] != self.pts[-1]:
                self.pts.append(chain[i])
                self.idx.append(i)
        if len(self.pts) > 1 and self.pts[-1] == self.pts[0]:
            self.pts.pop()
            self.idx.pop()
        self.n = len(self.pts)
        xs = [p[0] for p in chain] or [0]
        ys = [p[1] for p in chain] or [0]
        self.box = (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
        self.z = [self.z_order(x, y) for x, y in self.pts]
        self.zlist = sorted(
            range(self.n),
            key=lambda v: (self.z[v], self.pts[v][0], self.pts[v][1], self.idx[v]),
        )
        self.zpos = [0] * self.n
        for k, v in enumerate(self.zlist):
            self.zpos[v] = k

    def z_order(self, x: float, y: float) -> int:
        """VERTEX_SET::zOrder: the Morton code of a point in the box."""
        x0, y0, w, h = self.box
        fx = min(1.0, max(0.0, (x - x0) / w)) if w else 0.0
        fy = min(1.0, max(0.0, (y - y0) / h)) if h else 0.0
        return _spread(int(fx * 32767.0)) | (_spread(int(fy * 32767.0)) << 1)

    def next(self, v: int) -> int:
        return (v + 1) % self.n

    def prev(self, v: int) -> int:
        return (v - 1) % self.n

    def next_z(self, v: int) -> int | None:
        k = self.zpos[v] + 1
        return self.zlist[k] if k < self.n else None

    def prev_z(self, v: int) -> int | None:
        k = self.zpos[v] - 1
        return self.zlist[k] if k >= 0 else None

    def next_outline(self, v: int) -> int:
        """getNextOutlineVertex: at a fracture point, on round the edge it
        is on, not across."""
        p, nxt = self.pts[v], self.pts[self.next(v)]
        for t in (self.next_z(v), self.prev_z(v)):
            if (
                t is not None
                and self.pts[t] == p
                and self.pts[self.prev(t)] == nxt
                and p[1] == nxt[1]
            ):
                return self.next(t)
        return self.next(v)

    def prev_outline(self, v: int) -> int:
        """getPrevOutlineVertex."""
        p = self.pts[v]
        for t in (self.next_z(v), self.prev_z(v)):
            if t is not None and self.pts[t] == p and p[1] == self.pts[self.prev(v)][1]:
                return self.prev(t)
        return self.prev(v)

    def area(self, p: int, q: int, r: int) -> float:
        (px, py), (qx, qy), (rx, ry) = self.pts[p], self.pts[q], self.pts[r]
        return (qy - py) * (rx - qx) - (qx - px) * (ry - qy)

    def locally_inside(self, a: int, b: int) -> bool:
        an, ap = self.next_outline(a), self.prev_outline(a)
        if self.area(ap, a, an) < 0:
            return self.area(a, b, an) >= 0 and self.area(a, ap, b) >= 0
        return self.area(a, b, ap) < 0 or self.area(a, an, b) < 0

    def _bulges(self, a: int, b: int, limit: float, step) -> bool:
        x0, y0 = self.pts[a]
        x_change = y_change = False
        p, checked = step(a), 0
        while (
            self.pts[p] != self.pts[b]
            and self.pts[p] != self.pts[a]
            and checked < self.n
            and not (x_change and y_change)
        ):
            x_change |= abs(self.pts[p][0] - x0) > limit
            y_change |= abs(self.pts[p][1] - y0) > limit
            p = step(p)
            checked += 1
        if checked >= self.n:
            return False
        return self.pts[p] == self.pts[a] or (x_change and y_change)

    def substantial(self, a: int, b: int, limit: float) -> bool:
        return self._bulges(a, b, limit, self.next_outline) and self._bulges(
            a, b, limit, self.prev_outline
        )


def _spread(v: int) -> int:
    """A 16-bit number's bits spread to every other bit (zOrder's
    interleave)."""
    v = (v | (v << 8)) & 0x00FF00FF
    v = (v | (v << 4)) & 0x0F0F0F0F
    v = (v | (v << 2)) & 0x33333333
    return (v | (v << 1)) & 0x55555555


class _Search:
    """POLYGON_TEST on one outline: the vertices near each, by a grid."""

    def __init__(self, chain: list[Point], limit: float):
        self.o = _Outline(chain)
        self.limit = limit
        self.cell = max(1, int(limit))
        self.grid: dict[tuple[int, int], list[int]] = {}
        for v, (x, y) in enumerate(self.o.pts):
            self.grid.setdefault((x // self.cell, y // self.cell), []).append(v)

    def kinks(self, v: int) -> list[int]:
        """getKink: the vertices nearest v that pair with it, first the one
        KiCad takes. KiCad walks the z-order list up from v, then down, and
        keeps the first of the nearest; the grid finds the same vertices
        (every one within limit is in the z range), visited in that order.
        Several are as near where vertices share a point."""
        o, limit, cell = self.o, self.limit, self.cell
        if o.locally_inside(o.prev(v), o.next(v)):
            return []  # not a concave vertex
        x, y = o.pts[v]
        near = [
            w
            for gx in (x // cell - 1, x // cell, x // cell + 1)
            for gy in (y // cell - 1, y // cell, y // cell + 1)
            for w in self.grid.get((gx, gy), ())
        ]
        up = sorted((w for w in near if o.zpos[w] > o.zpos[v]), key=o.zpos.__getitem__)
        down = sorted(
            (w for w in near if o.zpos[w] < o.zpos[v]),
            key=o.zpos.__getitem__,
            reverse=True,
        )
        best: list[int] = []
        best_d2 = limit * limit
        for w in up + down:
            d2 = (o.pts[w][0] - x) ** 2 + (o.pts[w][1] - y) ** 2
            if (
                abs(o.idx[w] - o.idx[v]) > 1
                and 0 < d2 <= best_d2
                and (d2 < best_d2 or best)
                and o.locally_inside(w, v)
                and o.substantial(w, v, limit)
                and o.substantial(v, w, limit)
            ):
                if d2 < best_d2:
                    best, best_d2 = [], d2
                best.append(w)
        return best


def find_necks(chain: list[Point], limit: float) -> list[Neck]:
    """Every neck narrower than `limit` in one fractured outline, as KiCad's
    POLYGON_TEST::FindPairs finds them."""
    search = _Search(chain, limit)
    o = search.o
    if o.n < 4:
        return []
    pairs: set[tuple[int, int]] = set()
    hits: set[int] = set()
    for v in range(1, o.n):
        if v in hits:
            continue
        found = search.kinks(v)
        w = found[0] if found else None
        if w is None or w in hits:
            continue
        pair = (o.idx[v], o.idx[w])
        if pair in pairs:
            continue
        pairs.add(pair)
        hits.update({v, w, o.next(v), o.prev(v), o.next(w), o.prev(w)})
    by_index = {o.idx[v]: o.pts[v] for v in range(o.n)}
    return [Neck(by_index[i], by_index[j]) for i, j in sorted(pairs)]


def neck_pairs(chain: list[Point], limit: float) -> list[Neck]:
    """Every pair find_necks could report, whichever way round the outline
    it is met. KiCad's DRC merges a net's copper from its items in the
    order of their addresses in memory, so its outline can start at
    another vertex from run to run; each pair found keeps its vertices and
    their neighbours from any other, so where necks crowd it reports a
    different few of them (ICARUS rev A, GND on In2.Cu: necks of 0.0183,
    0.0267 and 0.0464 mm in 11 runs of 12, of 0.0183 twice and 0.0267 in
    the other). Every concave vertex with its nearest partners."""
    search = _Search(chain, limit)
    o = search.o
    if o.n < 4:
        return []
    return [Neck(o.pts[v], o.pts[w]) for v in range(o.n) for w in search.kinks(v)]
