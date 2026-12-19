"""Pack each passive next to the pins it serves.

Two boards placed their passives the same way, by scripts of their own:
anchors (ICs, connectors, crystals) placed by hand, then every two-pad part
packed at the legal spot and quarter-turn that puts its pads closest to the
anchor pins on the same nets. This is that packer.

  * Legal means inside the outline and at least `edge` from it, out of
    every footprint rule area on the packed side, clear of every courtyard
    already there by `gap`, and clear of pads: imported courtyards do not
    always cover their own pads, and a cap packed against one landed on a
    pin.
  * On a routed board, a pad also stays clear of every track on its side
    that belongs to another net, by the board's own minimum clearance: a
    part added later was packed with its pad on a supply track. A track of
    the pad's own net is not in its way, and the spot a part already
    stands on is never refused for its tracks, so packing a routed board
    again moves nothing the routing was drawn to.
  * Out of a fine-pitch connector's escape zone: a band `escape` deep in
    front of each pad in a row at 0.5 mm pitch or finer, on the side away
    from the connector's body. A resistor packed 1.0 mm in front of a
    USB-C's pad row left two of its pads with no way out. A part with a pad
    on that pad's net may stand there (a CC pull-down belongs in front of
    its CC pin), and a pad on no other pad's net needs no way out. An IC
    keeps no zone: its decoupling caps belong against its pins.
  * A pad aims at the nearest anchor pad on its own net, ground aside (it
    is everywhere). A pin target (`pins`) aims a part at one pad instead:
    on a rail with many pins, nearest is whichever part happens to be
    closest, not the one the cap decouples.
  * Parts are packed breadth-first out from the anchors over the net graph,
    so a chain (pin, L, C) goes down link by link, each placed part
    becoming an anchor for the next; within one ring, nets named in `first`
    go first, then parts with a ground pad (decoupling), then by reference.
    The same anchors always give the same placement.

The geometry comes from pcbnew (kforge.board.layout), which applies each
quarter turn and side exactly as kforge board sync will, so nothing here
re-derives KiCad's flip or rotation. Frame: the outline drawing's, mm, y up.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError

GROUND = "GND"
TURNS = (0, 90, 180, 270)
# Copper a packed pad keeps away from: an anchor's pad, another net's track.
PAD_CLEAR = 0.15

# A connector's pins are escaped through a zone in front of them at this
# pitch or finer, and its reference starts with one of these.
FINE_PITCH = 0.5
CONNECTOR = re.compile(r"(J|P|CN)\d")

Box = tuple[float, float, float, float]
Point = tuple[float, float]


@dataclass
class Layout:
    """A board's geometry for packing, as pcbnew reports it (see the module
    docstring for the frame). Each part: side, pos, rot, pads (num, net,
    pos, box, sides), box (its courtyard, or None), and for a two-pad part
    `shapes[side][turn]`: pad offsets and courtyard box about its anchor."""

    outline: list[list[list[float]]]
    holes: list[list[list[float]]]
    keepouts: dict[str, list[list[list[float]]]]
    vias: list[list]  # x, y, diameter, and the outer sides it reaches
    parts: dict[str, dict]
    # Tracks on the outer layers: x1, y1, x2, y2, width, side, net.
    tracks: list[list] = field(default_factory=list)
    # The board's minimum copper clearance, mm; None when it was not read.
    clearance: float | None = None


@dataclass
class PackResult:
    placements: dict[str, tuple[float, float, float, str]] = field(default_factory=dict)
    unplaced: list[str] = field(default_factory=list)
    # Parts left where they are because they are locked on the board, though
    # no placement file named them as anchors.
    locked: tuple[str, ...] = ()


def _refkey(ref: str):
    m = re.match(r"([A-Za-z_]*)(\d*)", ref)
    if m is None:  # the pattern matches the empty string, so this cannot happen
        return ("", 0, ref)
    return (m.group(1), int(m.group(2) or 0), ref)


def _inside(poly, x: float, y: float) -> bool:
    c = False
    for (x1, y1), (x2, y2) in zip(poly, poly[1:] + poly[:1]):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            c = not c
    return c


def _seg_dist(p: Point, a: Point, b: Point) -> float:
    (px, py), (ax, ay), (bx, by) = p, a, b
    dx, dy = bx - ax, by - ay
    t = (
        0.0
        if dx == dy == 0
        else ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    )
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _box_seg_dist(box: Box, a: Point, b: Point) -> float:
    """Distance from a rectangle to a segment; 0 if they touch."""
    x0, y0, x1, y1 = box
    if any(x0 <= px <= x1 and y0 <= py <= y1 for px, py in (a, b)):
        return 0.0
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    sides = list(zip(corners, corners[1:] + corners[:1]))
    if any(_crosses(a, b, c, d) for c, d in sides):
        return 0.0
    return min(
        min(_seg_dist(c, a, b) for c in corners),
        min(_seg_dist(p, c, d) for p in (a, b) for c, d in sides),
    )


def _crosses(a: Point, b: Point, c: Point, d: Point) -> bool:
    def side(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def _box_hits_poly(box: Box, poly) -> bool:
    x0, y0, x1, y1 = box
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1), ((x0 + x1) / 2, (y0 + y1) / 2)]
    if any(_inside(poly, x, y) for x, y in pts):
        return True
    if any(x0 < px < x1 and y0 < py < y1 for px, py in poly):
        return True
    return any(
        _box_seg_dist(box, a, b) == 0.0 for a, b in zip(poly, poly[1:] + poly[:1])
    )


def _overlap(a: Box, b: Box, gap: float) -> bool:
    return (
        a[0] < b[2] + gap
        and b[0] < a[2] + gap
        and a[1] < b[3] + gap
        and b[1] < a[3] + gap
    )


class _Grid:
    """Boxes bucketed by 1 mm cell, so a candidate is tested only against
    what is near it: a board with a few hundred vias made every candidate
    walk all of them."""

    CELL = 1.0

    def __init__(self):
        self.cells: dict[tuple[int, int], list[Box]] = {}

    def _keys(self, box: Box, grow: float):
        c = self.CELL
        for i in range(
            math.floor((box[0] - grow) / c), math.floor((box[2] + grow) / c) + 1
        ):
            for j in range(
                math.floor((box[1] - grow) / c), math.floor((box[3] + grow) / c) + 1
            ):
                yield i, j

    def add(self, box: Box) -> None:
        for k in self._keys(box, 0.0):
            self.cells.setdefault(k, []).append(box)

    def hits(self, box: Box, gap: float) -> bool:
        return any(
            _overlap(box, o, gap)
            for k in self._keys(box, gap)
            for o in self.cells.get(k, ())
        )


class _Tracks:
    """The tracks on one side, bucketed like _Grid: a routed board has
    thousands, and a candidate is near a handful."""

    def __init__(self, tracks, side: str):
        self.grid = _Grid()
        self.cells: dict[tuple[int, int], list[tuple]] = {}
        for x1, y1, x2, y2, width, on, net in tracks:
            if on != side:
                continue
            a, b, half = (x1, y1), (x2, y2), width / 2
            for k in self.grid._keys(_grow(_bbox((a, b)), half), 0.0):
                self.cells.setdefault(k, []).append((a, b, half, net))

    def near(self, box: Box, clear: float, net: str) -> bool:
        """Is copper of another net within `clear` of this pad?"""
        return any(
            (other != net or not net) and _box_seg_dist(box, a, b) < half + clear
            for k in self.grid._keys(box, clear)
            for a, b, half, other in self.cells.get(k, ())
        )


class _Packer:
    def __init__(self, layout: Layout, side: str, gap: float, edge: float):
        self.layout, self.side, self.gap, self.edge = layout, side, gap, edge
        self.occupied = _Grid()
        self.tracks = _Tracks(layout.tracks, side)
        # A via is an obstacle only on a side it reaches, as the box it
        # covers; a laser via between F.Cu and In1.Cu never reaches the back.
        for v in layout.vias:
            x, y, d = v[0], v[1], v[2]
            if len(v) < 4 or side in v[3]:
                self.occupied.add((x - d / 2, y - d / 2, x + d / 2, y + d / 2))
        # Each edge with its bounding box, so one far from a candidate is
        # dismissed without measuring: measuring every edge for every
        # candidate took 86 s to pack six parts on a real board.
        self.edges = [
            (_bbox((a, b)), (a[0], a[1]), (b[0], b[1]))
            for poly in layout.outline + layout.holes
            for a, b in zip(poly, poly[1:] + poly[:1])
        ]
        self.keepouts = [(_bbox(k), k) for k in layout.keepouts.get(side, [])]
        # Escape zones in front of fine-pitch connector pads, each with the
        # net that may stand in it.
        self.zones: list[tuple[Box, str]] = []

    def legal(self, box: Box) -> bool:
        # Cheapest and most often decisive first.
        if self.occupied.hits(box, self.gap):
            return False
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        if not any(_inside(p, cx, cy) for p in self.layout.outline):
            return False
        if any(_inside(h, cx, cy) for h in self.layout.holes):
            return False
        if any(
            _overlap(box, eb, self.edge) and _box_seg_dist(box, a, b) < self.edge
            for eb, a, b in self.edges
        ):
            return False
        return not any(
            _overlap(box, kb, 0.0) and _box_hits_poly(box, k) for kb, k in self.keepouts
        )

    def out_of_escapes(self, part, box: Box) -> bool:
        """Is `box` clear of every escape zone but those of its own nets?"""
        nets = {p["net"] for p in part["pads"]}
        return not any(
            net not in nets and _overlap(box, zb, self.gap) for zb, net in self.zones
        )

    def pads_clear(self, part, shape, x: float, y: float, turn: int) -> bool:
        """No pad of `part`, placed at (x, y) in this turn, is on or within
        the board's clearance of a track of another net.

        Where the part already stands is always clear: the tracks there
        were routed to it, and refusing the spot over a rounded pad corner
        or a clearance read differently would move a part off its routing."""
        if not self.tracks.cells:
            return True
        quarter = round(turn - part["rot"]) % 180 == 90
        if (
            part["side"] == self.side
            and round(turn - part["rot"]) % 360 == 0
            and math.dist((x, y), part["pos"]) < 0.006
        ):
            return True
        clear = self.layout.clearance
        clear = PAD_CLEAR if clear is None else clear
        for p in part["pads"]:
            x0, y0, x1, y1 = p["box"]
            w, h = (y1 - y0, x1 - x0) if quarter else (x1 - x0, y1 - y0)
            dx, dy = shape["pads"][p["num"]]
            box = (x + dx - w / 2, y + dy - h / 2, x + dx + w / 2, y + dy + h / 2)
            if self.tracks.near(box, clear, p["net"]):
                return False
        return True


def pack(
    layout: Layout,
    *,
    anchors: set[str],
    side: str = "F",
    pins: dict[str, tuple[str, str]] | None = None,
    first: list[str] | None = None,
    gap: float = 0.05,
    edge: float = 0.35,
    reach: float = 13.0,
    escape: float = 1.5,
) -> PackResult:
    """Pack every part not in `anchors` onto `side`. See the module
    docstring. Raises ForgeError for an unanchored part that is not two-pad,
    and for a pin target naming a pad that does not exist."""
    parts = layout.parts
    pins = pins or {}
    first_nets: list[str] = first or []
    # A part locked on the board stays where it is, named as an anchor or
    # not: it is one, and the rest pack around it.
    locked = sorted(
        (r for r in parts if parts[r].get("locked") and r not in anchors), key=_refkey
    )
    anchors = anchors | set(locked)
    movable = sorted((r for r in parts if r not in anchors), key=_refkey)
    odd = [
        r
        for r in movable
        if len(parts[r]["pads"]) != 2 or side not in parts[r]["shapes"]
    ]
    if odd:
        raise ForgeError(
            f"{odd} are neither anchored nor two-pad parts: anchor them in the placements"
        )
    for ref, (to, num) in pins.items():
        if to not in parts or not any(p["num"] == num for p in parts[to]["pads"]):
            raise ForgeError(f"pin target {ref}={to}:{num}: no such pad")

    packer = _Packer(layout, side, gap, edge)
    pads_on: dict[str, int] = {}
    for part in parts.values():
        for p in part["pads"]:
            pads_on[p["net"]] = pads_on.get(p["net"], 0) + 1
    wired = {n for n, k in pads_on.items() if n and k > 1}
    targets: dict[str, list[Point]] = {}
    pin_at: dict[tuple[str, str], tuple[Point, str]] = {}
    for ref in sorted(anchors & set(parts), key=_refkey):
        part = parts[ref]
        if part["box"] and part["side"] == side:
            packer.occupied.add(tuple(part["box"]))
        for p in part["pads"]:
            pin_at[(ref, p["num"])] = (tuple(p["pos"]), p["net"])
            if side in p["sides"]:
                packer.occupied.add(_grow(tuple(p["box"]), PAD_CLEAR))
            if p["net"]:
                targets.setdefault(p["net"], []).append(tuple(p["pos"]))

        if escape > 0 and CONNECTOR.match(ref):
            packer.zones += escape_zones(part, side, escape, wired)

    def nets_of(ref):
        return {p["net"] for p in parts[ref]["pads"] if p["net"] and p["net"] != GROUND}

    # Breadth-first rings out from the anchored nets.
    depth, frontier, left, level = {}, set(targets) - {GROUND}, set(movable), 0
    while left:
        ring = {r for r in left if nets_of(r) & frontier} or set(left)
        for r in ring:
            depth[r] = level
            frontier |= nets_of(r)
        left -= ring
        level += 1

    # How many anchor pins each net offers. A part whose only home is one
    # pin (a feedback divider on FB) is packed before parts on a rail that
    # many pins, or earlier parts on it, would satisfy anywhere: seven bulk
    # caps packed first once took every spot beside a boost converter.
    pins_on = {net: len(points) for net, points in targets.items()}

    def homes(ref):
        if ref in pins:
            return 1
        return min((pins_on[n] for n in nets_of(ref) if n in pins_on), default=10**6)

    def priority(ref):
        on_first = [first_nets.index(n) for n in nets_of(ref) if n in first_nets]
        grounded = any(p["net"] == GROUND for p in parts[ref]["pads"])
        return (
            0 if on_first else 1,
            min(on_first, default=0),
            depth[ref],
            homes(ref),
            0 if grounded else 1,
            _refkey(ref),
        )

    result = PackResult(locked=tuple(locked))
    for ref in sorted(movable, key=priority):
        part = parts[ref]
        aim: dict[str, list[Point]] = {}
        if ref in pins:
            point, net = pin_at[pins[ref]]
            aim[net] = [point]
        for p in part["pads"]:
            net = p["net"]
            if net and net != GROUND and net not in aim and targets.get(net):
                aim[net] = targets[net]
        if not aim and targets.get(GROUND):
            aim[GROUND] = targets[GROUND]
        if not aim:
            result.unplaced.append(ref)
            continue
        best = _search(packer, part, aim, reach)
        if best is None:
            result.unplaced.append(ref)
            continue
        _, x, y, turn = best
        shape = part["shapes"][side][str(turn)]
        b = shape["box"]
        packer.occupied.add((x + b[0], y + b[1], x + b[2], y + b[3]))
        for p in part["pads"]:
            dx, dy = shape["pads"][p["num"]]
            if p["net"]:
                targets.setdefault(p["net"], []).append((x + dx, y + dy))
        result.placements[ref] = (x, y, float(turn), side)
    return result


def escape_zones(
    part: dict, side: str, depth: float, wired: set[str] | None = None
) -> list[tuple[Box, str]]:
    """The box each fine-pitch pad of `part` on `side` escapes through,
    with the pad's net; only pads on a net in `wired`, when given. The box:
    the pad swept `depth` outward, across its row and away from the part's
    body (its courtyard's middle, or its pads'), grown by PAD_CLEAR. A pad
    on the body's own centre line, as in a lone row, escapes both ways."""
    pads = [
        p
        for p in part["pads"]
        if p["net"] and side in p["sides"] and (wired is None or p["net"] in wired)
    ]
    every = [tuple(p["pos"]) for p in part["pads"]]
    if part["box"]:
        b = part["box"]
        mid = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
    else:
        mid = (
            sum(x for x, _ in every) / len(every),
            sum(y for _, y in every) / len(every),
        )
    zones = []
    for p in pads:
        px, py = p["pos"]
        near = [
            (math.dist((px, py), q), q)
            for q in every
            if 0.01 < math.dist((px, py), q) <= FINE_PITCH + 0.01
        ]
        if not near:
            continue
        d, (qx, qy) = min(near)
        nx, ny = -(qy - py) / d, (qx - px) / d  # across the row
        side_of = (px - mid[0]) * nx + (py - mid[1]) * ny
        ways = (1,) if side_of > 0.05 else (-1,) if side_of < -0.05 else (1, -1)
        box = tuple(p["box"])
        for w in ways:
            dx, dy = w * nx * depth, w * ny * depth
            moved = (box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy)
            hull = (
                min(box[0], moved[0]),
                min(box[1], moved[1]),
                max(box[2], moved[2]),
                max(box[3], moved[3]),
            )
            zones.append((_grow(hull, PAD_CLEAR), p["net"]))
    return zones


def _bbox(points) -> Box:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _grow(box: Box, by: float) -> Box:
    return (box[0] - by, box[1] - by, box[2] + by, box[3] + by)


def _search(packer, part, aim, reach, step=0.1):
    """The lowest-cost legal spot and turn, searched in rings out from each
    pin the part aims at, nearest pins first; each search stops once its
    ring is farther out than the best cost found so far.

    Each pin, not the centroid of them all: a rail with pins at both ends
    of the board puts its centroid in the middle, where nothing it serves
    is."""
    centres = sorted({(round(x, 1), round(y, 1)) for ts in aim.values() for x, y in ts})
    best = None
    for cx, cy in centres:
        best = _rings(packer, part, aim, cx, cy, reach, step, best)
    return best


def _rings(packer, part, aim, cx, cy, reach, step, best):
    shapes, pads = part["shapes"][packer.side], part["pads"]
    for ring in range(int(reach / step) + 1):
        r = ring * step
        n = max(8, int(2 * math.pi * r / step)) if ring else 1
        for k in range(n):
            a = 2 * math.pi * k / n
            x, y = round(cx + r * math.cos(a), 2), round(cy + r * math.sin(a), 2)
            for turn in TURNS:
                shape = shapes[str(turn)]
                b = shape["box"]
                box = (x + b[0], y + b[1], x + b[2], y + b[3])
                if not packer.legal(box) or not packer.out_of_escapes(part, box):
                    continue
                if not packer.pads_clear(part, shape, x, y, turn):
                    continue
                cost = 0.0
                for p in pads:
                    if p["net"] in aim:
                        dx, dy = shape["pads"][p["num"]]
                        cost += min(
                            math.dist((x + dx, y + dy), t) for t in aim[p["net"]]
                        )
                if best is None or cost < best[0]:
                    best = (cost, x, y, turn)
        if best is not None and r > best[0] + 1.0:
            break
    return best


def write_placements(path: Path, placements: dict[str, tuple]) -> None:
    """Write placements as kforge board sync --place reads them."""
    lines = [
        "# GENERATED by kforge board place: passives packed beside their pins.",
        "",
    ]
    for ref in sorted(placements, key=_refkey):
        x, y, rot, side = placements[ref]
        lines += [f"[place.{ref}]", f"x = {x}", f"y = {y}", f"rot = {float(rot)}",
                  f'side = "{side}"', ""]  # fmt: skip
    Path(path).write_text("\n".join(lines))


def board_layout(pcb: Path) -> Layout:
    """The board's geometry, read through pcbnew (kforge.board._swig39's
    layout mode)."""
    from kforge.board import _run

    d = _run({"pcb": str(Path(pcb).resolve())}, "layout")
    return Layout(
        outline=d["outline"], holes=d["holes"], keepouts=d["keepouts"],
        vias=d["vias"], parts=d["parts"], tracks=d.get("tracks", []),
        clearance=d.get("clearance"),
    )  # fmt: skip


def dxf_keepouts(path: Path, layer: str) -> list[list[list[float]]]:
    """Every closed loop on one layer of a DXF, as a polygon in its own
    frame (the outline drawing's, as placements are). For keep-outs that
    only steer the packer: one drawn as a board rule area would also be a
    DRC rule, and flag every part already inside it."""
    from kforge.board import _loop_points, _loops
    from kforge.board.dxf import read_dxf

    on = [e for e in read_dxf(Path(path)) if e.layer == layer]
    if not on:
        raise ForgeError(f"{Path(path).name}: no entity on layer {layer}")
    return [
        [list(p) for p in _loop_points(loop)]
        for loop in _loops(on, f"{Path(path).name} {layer}")
    ]
