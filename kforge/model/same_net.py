"""Thin slots between two tracks of one net: the gap a clearance check never
measures, because the copper on both sides is the same net.

A fab etches the copper a board's layer adds up to, not its nets, and a
slot of bare laminate narrower than the house can open is a defect whatever
nets sit either side. JLCPCB publishes a same-net track spacing for it. Two
parallel power tracks 0.7925 mm apart on centre, 0.40 and 0.80 mm wide, left
0.1925 mm between their edges: KiCad's DRC and FAB-DFM passed it.

What counts as a slot, for two tracks (straight or curved) of one net on
one layer:

  * Tracks that touch or overlap have no gap between them. Two straight
    tracks that touch can be near each other only in the wedge round the
    point where they touch, so the narrow mouth of a V where two tracks
    meet at an angle is not a slot. A curved track can touch another and
    come back near it elsewhere; so the test is made along the track,
    and a stretch where the two stay nearer than the limit is skipped
    only when it runs into the point where they touch.
  * A gap the net's own copper fills is no gap: another of its tracks (a
    short piece that joins the two), a via, a pad or the pour's fill.
    The gap is measured across its narrowest line, and is bare where any
    point of that line is.
  * A gap whose two sides are two pads of one part is the footprint's pad
    gap: tracks that end on adjacent pads of a fine-pitch part, joined
    beyond them, leave the gap the footprint already has, and the house
    etches it between pads of different nets too (MRBP's RP2040, pins 44
    and 45; maintainer's decision, 2026-12-27). Tracks wider than their
    pads still make a slot, as their copper, not the pads', bounds it.
  * Two tracks joined close to a bare gap are one route turning a corner,
    not a slot. A router's dogleg, a chamfered bend or a fan-out from one
    pad joins its tracks through a third piece, a via or a pad, and leaves
    a notch of bare board inside the bend narrower than any house's limit.
    So a bare point is a slot only where the two tracks are not joined by
    the net's copper on that layer within (w1 + w2) / 2 + limit of it (a
    square of that half side). On dyad.ink's main board every one of the
    twelve notches a check without this rule found was such a bend, and
    ICARUS's meanders, which double back on themselves, are still slots.
    The tradeoff: a parallel run joined at both ends and shorter than
    about twice that distance is passed as a bend.

A slot is reported once for each pair of tracks, at its narrowest point
outside the reach of a join; that can be wider than the narrowest bare
point of the pocket it opens into.

Pure geometry in millimetres, like the readers it takes a Design from.
Pads are taken as kforge.model.vias takes them: their outline for round,
oval and roundrect pads, their box for custom and trapezoid ones, which
can only claim more copper than is there and so hide a slot, never make
one.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

from kforge.model import Design, Land, Part, Track, Via
from kforge.model.ampacity import _track_points
from kforge.model.vias import (
    _distance_to_land,
    _on_land,
    absolute_pad_center,
    in_pad_frame,
)
from kforge.model.zones import _point_in_ring

# How far apart the points along a track the gap is measured from are. Far
# finer than any slot worth finding; the narrowest point of each pair of
# straight pieces is measured as well, so a short slot is never stepped over.
_STEP_MM = 0.05
# Copper this close is touching: float noise on two tracks drawn edge to edge.
_TOUCH_MM = 1e-6
# Points tested across a gap for bare laminate.
_ACROSS = 7

Piece = tuple[float, float, float, float]  # a straight bit of centre line


@dataclass(frozen=True)
class SameNetGap:
    net: str
    layer: str
    gap_mm: float
    # The middle of the gap at its narrowest, in board coordinates.
    x_mm: float
    y_mm: float
    widths_mm: tuple[float, float]


def _nearest_on(px: float, py: float, s: Piece) -> tuple[float, float]:
    ax, ay, bx, by = s
    dx, dy = bx - ax, by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return ax, ay
    u = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return ax + u * dx, ay + u * dy


def _crossing(s: Piece, t: Piece) -> tuple[float, float] | None:
    ax, ay, bx, by = s
    cx, cy, dx, dy = t
    rx, ry, qx, qy = bx - ax, by - ay, dx - cx, dy - cy
    den = rx * qy - ry * qx
    if den == 0:
        return None
    u = ((cx - ax) * qy - (cy - ay) * qx) / den
    v = ((cx - ax) * ry - (cy - ay) * rx) / den
    if 0 <= u <= 1 and 0 <= v <= 1:
        return ax + u * rx, ay + u * ry
    return None


def _closest_on_s(s: Piece, t: Piece) -> tuple[float, float]:
    """The point of piece s nearest piece t. Two straight pieces that do
    not cross are nearest at an end of one of them."""
    hit = _crossing(s, t)
    if hit is not None:
        return hit
    best = None
    for px, py in ((s[0], s[1]), (s[2], s[3])):
        qx, qy = _nearest_on(px, py, t)
        d = math.hypot(qx - px, qy - py)
        if best is None or d < best[0]:
            best = (d, px, py)
    for qx, qy in ((t[0], t[1]), (t[2], t[3])):
        px, py = _nearest_on(qx, qy, s)
        d = math.hypot(qx - px, qy - py)
        if best is None or d < best[0]:
            best = (d, px, py)
    assert best is not None
    return best[1], best[2]


def _clip(s: Piece, box: tuple[float, float, float, float]):
    """The stretch of piece s inside box, as fractions (u0, u1) of its
    length, or None (Liang-Barsky)."""
    ax, ay, bx, by = s
    dx, dy = bx - ax, by - ay
    u0, u1 = 0.0, 1.0
    for p, q in (
        (-dx, ax - box[0]),
        (dx, box[2] - ax),
        (-dy, ay - box[1]),
        (dy, box[3] - ay),
    ):
        if p == 0:
            if q < 0:
                return None
            continue
        r = q / p
        if p < 0:
            u0 = max(u0, r)
        else:
            u1 = min(u1, r)
        if u0 > u1:
            return None
    return u0, u1


class _Item:
    """One track as straight pieces of centre line, with its half width
    and the box its copper fills."""

    def __init__(self, track: Track):
        self.track = track
        self.half = track.width_mm / 2
        pts = _track_points(track)
        self.pieces: list[Piece] = [
            (x0, y0, x1, y1) for (x0, y0), (x1, y1) in itertools.pairwise(pts)
        ]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        self.box = (min(xs), min(ys), max(xs), max(ys))

    def distance(self, px: float, py: float) -> tuple[float, float, float]:
        """From a point to this track's centre line, and the nearest point."""
        best = (math.inf, 0.0, 0.0)
        for s in self.pieces:
            qx, qy = _nearest_on(px, py, s)
            d = math.hypot(qx - px, qy - py)
            if d < best[0]:
                best = (d, qx, qy)
        return best


def _land_on(part: Part, land: Land, layer: str) -> bool:
    if land.layers:
        return any(
            x == layer or x == "*.Cu" or (x == "F&B.Cu" and layer in ("F.Cu", "B.Cu"))
            for x in land.layers
        )
    if land.drill_mm:
        return True
    return {"F": "F.Cu", "B": "B.Cu"}.get(part.side or "") == layer


def _via_on(via: Via, layer: str, order: tuple[str, ...]) -> bool:
    if via.kind == "through":
        return True
    if (
        layer not in order
        or via.top_layer not in order
        or via.bottom_layer not in order
    ):
        return False
    a, b = sorted((order.index(via.top_layer), order.index(via.bottom_layer)))
    return a <= order.index(layer) <= b


_CELL_MM = 1.0  # the grid the net's tracks are filed on, to find them by place


def _cells(box: tuple[float, float, float, float]):
    for gx in range(math.floor(box[0] / _CELL_MM), math.floor(box[2] / _CELL_MM) + 1):
        for gy in range(
            math.floor(box[1] / _CELL_MM), math.floor(box[3] / _CELL_MM) + 1
        ):
            yield gx, gy


def _seg_distance(s: Piece, t: Piece) -> float:
    px, py = _closest_on_s(s, t)
    qx, qy = _nearest_on(px, py, t)
    return math.hypot(qx - px, qy - py)


class _Copper:
    """A net's copper on one layer, to ask whether a point is on it and
    whether two of its tracks are joined near a point."""

    def __init__(self, design: Design, layer: str, net: str, items: list[_Item]):
        self.items = items
        self.grid: dict[tuple[int, int], list[int]] = {}
        for i, it in enumerate(items):
            b, h = it.box, it.half
            for cell in _cells((b[0] - h, b[1] - h, b[2] + h, b[3] + h)):
                self.grid.setdefault(cell, []).append(i)
        order = design.stackup.copper_layers
        self.discs = [
            (v.x_mm, v.y_mm, v.size_mm / 2)
            for v in design.vias
            if v.net == net and v.size_mm > 0 and _via_on(v, layer, order)
        ]
        self.lands = []
        self.owners: list[str] = []  # the part each of self.lands belongs to
        for part in design.parts.values():
            for land in part.lands:
                if land.net == net and _land_on(part, land, layer):
                    cx, cy = absolute_pad_center(part, land)
                    reach = math.hypot(land.size_x_mm, land.size_y_mm) / 2
                    self.lands.append((cx, cy, reach, land))
                    self.owners.append(part.ref)
        self.zones = [z for z in design.zones if z.layer == layer and z.net == net]

    def _near(self, box: tuple[float, float, float, float]) -> list[int]:
        found: set[int] = set()
        for cell in _cells(box):
            found.update(self.grid.get(cell, ()))
        return sorted(found)

    def covers(self, x: float, y: float) -> bool:
        for i in self.grid.get(
            (math.floor(x / _CELL_MM), math.floor(y / _CELL_MM)), ()
        ):
            it = self.items[i]
            if it.distance(x, y)[0] <= it.half:
                return True
        for cx, cy, r in self.discs:
            if math.hypot(x - cx, y - cy) <= r:
                return True
        for entry in self.lands:
            cx, cy, reach, _ = entry
            near = abs(x - cx) <= reach and abs(y - cy) <= reach
            if near and self._on_land(entry, x, y, 0.0):
                return True
        return any(self._in_zone(z, x, y) for z in self.zones)

    def _land_at(self, x: float, y: float) -> int | None:
        for k, entry in enumerate(self.lands):
            cx, cy, reach, _ = entry
            near = abs(x - cx) <= reach and abs(y - cy) <= reach
            if near and self._on_land(entry, x, y, _TOUCH_MM):
                return k
        return None

    def between_pads(self, x0: float, y0: float, x1: float, y1: float) -> bool:
        """Whether a line across a gap runs from one pad of a part to
        another of the same part: the footprint's own pad gap, which the
        house etches between pads of different nets too."""
        a, b = self._land_at(x0, y0), self._land_at(x1, y1)
        return (
            a is not None
            and b is not None
            and a != b
            and self.owners[a] == self.owners[b]
        )

    @staticmethod
    def _in_zone(z, x: float, y: float) -> bool:
        return (
            z.min_x_mm <= x <= z.max_x_mm
            and z.min_y_mm <= y <= z.max_y_mm
            and _point_in_ring(x, y, z.points)
        )

    @staticmethod
    def _on_land(entry, x: float, y: float, reach: float) -> bool:
        cx, cy, _, land = entry
        dx, dy = in_pad_frame(land, x - cx, y - cy)
        hw, hh = land.size_x_mm / 2, land.size_y_mm / 2
        if reach == 0.0:
            return _on_land(dx, dy, hw, hh, land)
        return (
            _distance_to_land(dx, dy, hw, hh, land.shape, land.roundrect_rratio)
            <= reach
        )

    def linked(self, p: _Item, q: _Item, x: float, y: float, r: float) -> bool:
        """Whether tracks p and q are joined by the net's copper inside the
        square of half side r round (x, y): directly, or through other
        tracks, vias, pads and the pour. Joined that close, the bare board
        between them is the inside of a corner the route turns, not a
        slot."""
        box = (x - r, y - r, x + r, y + r)
        # Each track's centre line cut to the square.
        tracks: list[tuple[_Item, list[Piece]]] = []
        for i in self._near(box):
            it = self.items[i]
            cut = []
            for s in it.pieces:
                inside = _clip(s, box)
                if inside is not None:
                    u0, u1 = inside
                    dx, dy = s[2] - s[0], s[3] - s[1]
                    cut.append(
                        (s[0] + u0 * dx, s[1] + u0 * dy, s[0] + u1 * dx, s[1] + u1 * dy)
                    )
            if cut:
                tracks.append((it, cut))
        index = {id(it): k for k, (it, _) in enumerate(tracks)}
        if id(p) not in index or id(q) not in index:
            return False

        def inside(cx: float, cy: float, reach: float) -> bool:
            return (
                box[0] - reach <= cx <= box[2] + reach
                and box[1] - reach <= cy <= box[3] + reach
            )

        discs = [d for d in self.discs if inside(d[0], d[1], d[2])]
        lands = [e for e in self.lands if inside(e[0], e[1], e[2])]
        zones = [
            z
            for z in self.zones
            if not (
                z.min_x_mm > box[2]
                or z.max_x_mm < box[0]
                or z.min_y_mm > box[3]
                or z.max_y_mm < box[1]
            )
        ]
        # Walk out from p over copper that touches, until q is reached.
        # Elements: ("t", k) a track, ("d", k) a via, ("l", k) a pad,
        # ("z", k) a pour.
        point_cache: dict[int, list[tuple[float, float]]] = {}
        boxes = [
            (
                min(min(c[0], c[2]) for c in cut),
                min(min(c[1], c[3]) for c in cut),
                max(max(c[0], c[2]) for c in cut),
                max(max(c[1], c[3]) for c in cut),
            )
            for _, cut in tracks
        ]

        def points(k: int) -> list[tuple[float, float]]:
            """Track k's cut centre line as points a short step apart, to
            try against pads and pours."""
            if k not in point_cache:
                out = []
                for s in tracks[k][1]:
                    length = math.hypot(s[2] - s[0], s[3] - s[1])
                    n = max(1, math.ceil(length / (_STEP_MM / 2)))
                    out += [
                        (s[0] + (s[2] - s[0]) * j / n, s[1] + (s[3] - s[1]) * j / n)
                        for j in range(n + 1)
                    ]
                point_cache[k] = out
            return point_cache[k]

        def track_meets(k: int, kind: str, j: int) -> bool:
            a, ca = tracks[k]
            if kind == "t":
                b, cb = tracks[j]
                reach = a.half + b.half + _TOUCH_MM
                ba, bb = boxes[k], boxes[j]
                if (
                    ba[0] - reach > bb[2]
                    or bb[0] - reach > ba[2]
                    or ba[1] - reach > bb[3]
                    or bb[1] - reach > ba[3]
                ):
                    return False
                return any(_seg_distance(s, t) <= reach for s in ca for t in cb)
            if kind == "d":
                cx, cy, rad = discs[j]
                return any(
                    math.dist((cx, cy), _nearest_on(cx, cy, s)) <= a.half + rad
                    for s in ca
                )
            if kind == "l":
                return any(
                    self._on_land(lands[j], px, py, a.half) for px, py in points(k)
                )
            return any(self._in_zone(zones[j], px, py) for px, py in points(k))

        def meets(u: tuple[str, int], v: tuple[str, int]) -> bool:
            if u[0] == "t":
                return track_meets(u[1], v[0], v[1])
            if v[0] == "t":
                return track_meets(v[1], u[0], u[1])
            if "z" in (u[0], v[0]):
                other, z = (u, v) if v[0] == "z" else (v, u)
                if other[0] == "z":
                    return False
                at = discs[other[1]] if other[0] == "d" else lands[other[1]]
                return self._in_zone(zones[z[1]], at[0], at[1])
            if u[0] == v[0]:
                return False  # two vias, or two pads: not tried
            d, ld = (u, v) if u[0] == "d" else (v, u)
            cx, cy, rad = discs[d[1]]
            return self._on_land(lands[ld[1]], cx, cy, rad)

        unseen = (
            [("t", k) for k in range(len(tracks))]
            + [("d", k) for k in range(len(discs))]
            + [("l", k) for k in range(len(lands))]
            + [("z", k) for k in range(len(zones))]
        )
        start, goal = ("t", index[id(p)]), ("t", index[id(q)])
        unseen.remove(start)
        frontier = [start]
        while frontier:
            u = frontier.pop()
            reached = [v for v in unseen if meets(u, v)]
            if goal in reached:
                return True
            for v in reached:
                unseen.remove(v)
            frontier += reached
        return False


def _gaps_between(
    p: _Item, q: _Item, limit: float, copper: _Copper
) -> list[tuple[float, float, float]]:
    """Each slot between tracks p and q narrower than limit, as (gap, x, y)
    at its narrowest, measured from points along p."""
    touch = p.half + q.half
    near = touch + limit
    box = (q.box[0] - near, q.box[1] - near, q.box[2] + near, q.box[3] + near)
    # (distance along p, x, y), stepped along each piece inside q's reach,
    # with each piece's nearest point to each of q's pieces added.
    samples: list[tuple[float, float, float]] = []
    run = 0.0
    for s in p.pieces:
        length = math.hypot(s[2] - s[0], s[3] - s[1])
        inside = _clip(s, box)
        if inside is not None:
            u0, u1 = inside
            n = max(1, math.ceil((u1 - u0) * length / _STEP_MM))
            for k in range(n + 1):
                u = u0 + (u1 - u0) * k / n
                samples.append(
                    (
                        run + u * length,
                        s[0] + u * (s[2] - s[0]),
                        s[1] + u * (s[3] - s[1]),
                    )
                )
            for t in q.pieces:
                x, y = _closest_on_s(s, t)
                u = math.hypot(x - s[0], y - s[1]) / length if length else 0.0
                samples.append((run + u * length, x, y))
        run += length
    samples.sort()

    found = []
    stretch: list[tuple[float, float, float, float, float, float]] = []
    last = None

    def close() -> None:
        if not stretch or any(d <= touch + _TOUCH_MM for _, _, _, d, _, _ in stretch):
            return  # nothing near, or the wedge round where the two touch
        bare = []
        for at, x, y, d, qx, qy in stretch:
            ux, uy = (qx - x) / d, (qy - y) / d
            x0, y0 = x + ux * p.half, y + uy * p.half
            x1, y1 = qx - ux * q.half, qy - uy * q.half
            across = [
                (x0 + (x1 - x0) * k / (_ACROSS + 1), y0 + (y1 - y0) * k / (_ACROSS + 1))
                for k in range(1, _ACROSS + 1)
            ]
            if copper.between_pads(x0, y0, x1, y1):
                continue  # the footprint's pad gap, not one the tracks made
            if not all(copper.covers(cx, cy) for cx, cy in across):
                bare.append((d - touch, at, (x0 + x1) / 2, (y0 + y1) / 2))
        # Joined close by, the two sides are a corner of one route. Tried
        # narrowest first: only the narrowest point left is reported.
        r = touch + limit
        least = None
        for b in sorted(bare):
            if least is not None and b[0] > least + 1e-4:
                break
            if copper.linked(p, q, b[2], b[3], r):
                continue
            if least is None:
                least = b[0]
                narrow = []
            narrow.append(b)
        if least is None:
            return
        # Along a parallel slot every point is as narrow: take the middle
        # one along the track, so the place named does not hang on float
        # noise.
        narrow.sort(key=lambda b: b[1])
        g, _, x, y = narrow[len(narrow) // 2]
        found.append((g, x, y))

    for at, x, y in samples:
        d, qx, qy = q.distance(x, y)
        if d >= near:
            close()
            stretch, last = [], None
            continue
        if last is not None and at - last > _STEP_MM * 1.001 + 1e-9:
            close()
            stretch = []
        stretch.append((at, x, y, d, qx, qy))
        last = at
    close()
    return found


def same_net_gaps(design: Design, limit_mm: float) -> list[SameNetGap]:
    """Every slot narrower than limit_mm between two tracks of one net on
    one layer, as SameNetGap: one for each stretch along a pair of tracks
    where they run that close, at its narrowest."""
    groups: dict[tuple[str, str], list[_Item]] = {}
    for t in design.tracks:
        if t.net:
            groups.setdefault((t.layer, t.net), []).append(_Item(t))
    out: list[SameNetGap] = []
    for (layer, net), items in sorted(groups.items()):
        if len(items) < 2:
            continue
        reach = max(it.half for it in items) * 2 + limit_mm
        cell = max(1.0, reach)
        grid: dict[tuple[int, int], list[int]] = {}
        for i, it in enumerate(items):
            b = it.box
            pad = it.half + limit_mm / 2
            for gx in range(int((b[0] - pad) // cell), int((b[2] + pad) // cell) + 1):
                for gy in range(
                    int((b[1] - pad) // cell), int((b[3] + pad) // cell) + 1
                ):
                    grid.setdefault((gx, gy), []).append(i)
        pairs: set[tuple[int, int]] = set()
        for members in grid.values():
            for i, j in itertools.combinations(members, 2):
                pairs.add((i, j) if i < j else (j, i))
        copper = None
        for i, j in sorted(pairs):
            p, q = items[i], items[j]
            near = p.half + q.half + limit_mm
            if (
                p.box[0] - near > q.box[2]
                or q.box[0] - near > p.box[2]
                or p.box[1] - near > q.box[3]
                or q.box[1] - near > p.box[3]
            ):
                continue
            if copper is None:
                copper = _Copper(design, layer, net, items)
            for g, x, y in _gaps_between(p, q, limit_mm, copper):
                out.append(
                    SameNetGap(
                        net, layer, g, x, y, (p.track.width_mm, q.track.width_mm)
                    )
                )
    return out
