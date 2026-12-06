"""Where KiCad's connection_width finding is: a port of the neck search in
KiCad 10's pcbnew/drc/drc_test_provider_connection_width.cpp (POLYGON_TEST),
whose position kicad-cli's DRC report leaves out.

KiCad merges a net's copper on one layer (zone fill, tracks, vias, pads)
into one polygon, fractures it into single outlines, and looks at each
concave vertex for another vertex closer than the minimum width. A pair is
a neck when the copper on each side of the cut between them reaches the
limit away in both x and y ("substantial"), so a sharp corner or a thin tip
is not one. The neck's position is the pair's midpoint.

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
    exact repeats dropped, each vertex keeping its index in the chain."""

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
        # Vertices sharing a point: where a fracture joins a hole to the
        # outline, KiCad walks on round the edge it is on, not across.
        self.twins: dict[Point, list[int]] = {}
        for v, p in enumerate(self.pts):
            self.twins.setdefault(p, []).append(v)

    def next(self, v: int) -> int:
        return (v + 1) % self.n

    def prev(self, v: int) -> int:
        return (v - 1) % self.n

    def next_outline(self, v: int) -> int:
        p, nxt = self.pts[v], self.pts[self.next(v)]
        for t in self.twins[p]:
            if t != v and self.pts[self.prev(t)] == nxt and p[1] == nxt[1]:
                return self.next(t)
        return self.next(v)

    def prev_outline(self, v: int) -> int:
        p = self.pts[v]
        for t in self.twins[p]:
            if t != v and p[1] == self.pts[self.prev(v)][1]:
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


def find_necks(chain: list[Point], limit: float) -> list[Neck]:
    """Every neck narrower than `limit` in one fractured outline, as KiCad's
    POLYGON_TEST::FindPairs finds them."""
    o = _Outline(chain)
    if o.n < 4:
        return []
    cell = max(1, int(limit))
    grid: dict[tuple[int, int], list[int]] = {}
    for v, (x, y) in enumerate(o.pts):
        grid.setdefault((x // cell, y // cell), []).append(v)

    def kink(v: int) -> int | None:
        if o.locally_inside(o.prev(v), o.next(v)):
            return None  # not a concave vertex
        x, y = o.pts[v]
        best, best_d2 = None, limit * limit
        for gx in (x // cell - 1, x // cell, x // cell + 1):
            for gy in (y // cell - 1, y // cell, y // cell + 1):
                for w in grid.get((gx, gy), ()):
                    d2 = (o.pts[w][0] - x) ** 2 + (o.pts[w][1] - y) ** 2
                    if (
                        abs(o.idx[w] - o.idx[v]) > 1
                        and 0 < d2 < best_d2
                        and o.locally_inside(w, v)
                        and o.substantial(w, v, limit)
                        and o.substantial(v, w, limit)
                    ):
                        best, best_d2 = w, d2
        return best

    pairs: set[tuple[int, int]] = set()
    hits: set[int] = set()
    for v in range(1, o.n):
        if v in hits:
            continue
        w = kink(v)
        if w is None or w in hits:
            continue
        pair = (o.idx[v], o.idx[w])
        if pair in pairs:
            continue
        pairs.add(pair)
        hits.update({v, w, o.next(v), o.prev(v), o.next(w), o.prev(w)})
    by_index = {o.idx[v]: o.pts[v] for v in range(o.n)}
    return [Neck(by_index[i], by_index[j]) for i, j in sorted(pairs)]
