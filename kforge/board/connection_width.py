"""Where a board step makes copper narrower than the board's minimum
connection width, worked out by kforge rather than read off KiCad's DRC.

KiCad's connection_width check (pcbnew/drc/drc_test_provider_connection_
width.cpp, KiCad 10) merges each net's copper on a layer, finds every neck
narrower than the minimum (kforge.model.necks), and names the items within
that minimum of the neck's midpoint. Which of them kicad-cli's report lists
first follows the order of an R-tree, and changes from run to run (ICARUS
rev A: a pad and a track in some runs, the pad and a via in others); the
neck's net, layer and width do not. So the steps decide on the necks kforge
finds itself, the same every run, and hold KiCad's report to them:

  * made: whether a track or via a step is about to add would make a neck
    in its own net's copper, before the board is touched.
  * necks and new_necks: after the step and the refill, every neck on the
    nets it could change, and those that were not there before.
  * near: whether something the step added or widened could have made a
    neck: within the reach of a rule and a fill of it (fill_reach).
  * unexplained: the connection_width findings in KiCad's report that no
    neck kforge found accounts for, which a step refuses on.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

import pyclipper

from kforge import ForgeError
from kforge.board.clearance import Rules, _point_sq, _seg_sq
from kforge.board.copper import (
    ARC_HIGH_DEF,
    DRC_EPSILON,
    Polygon,
    _Board,
    _circle,
    _fractured,
    _nm,
    _oval,
)
from kforge.model.dru import _parse
from kforge.model.necks import find_necks, neck_pairs

Point = tuple[int, int]

# ADVANCED_CFG m_ExtraClearance (0.0005 mm by default), which KiCad adds to
# its DRC epsilon before doubling it for a neck between two knockouts.
EXTRA_CLEARANCE_NM = 500

# How far a point of one reading of some copper can be from the outline of
# another reading of the same copper. Each reader rounds every coordinate
# to a whole nm, so the same vertex can be 1 nm off on each axis, sqrt(2)
# nm apart: pcbnew's and kforge.board.copper's outlines of ICARUS rev A's
# GND on In2.Cu have one 1.4 nm apart, and kforge.board.copper's on two
# machines one 1 nm apart. The next whole nm up.
ON_OUTLINE_NM = 2

# How far round a new track or via the up-front check (made) merges its
# net's copper. The copper is cut off there, which can change what the
# search finds next to the cut but not, at twenty times a 0.1 mm minimum,
# beside the new copper. Not derived; the check after the refill has the
# last word.
WINDOW_NM = 2_000_000

_NECK_RE = re.compile(
    r"connection width ([\d.]+) mm; actual ([\d.]+) mm\)\s*\(([^)]+)\)"
)
_NET_RE = re.compile(r"\[([^\]]+)\]")


@dataclass(frozen=True)
class BoardNeck:
    """A neck in one net's copper on one layer: the two outline points
    KiCad's search pairs, in nm."""

    net: str
    layer: str
    a: Point
    b: Point

    @property
    def width(self) -> float:
        return math.dist(self.a, self.b)

    @property
    def at(self) -> tuple[float, float]:
        """The midpoint, where KiCad's finding is."""
        return ((self.a[0] + self.b[0]) / 2, (self.a[1] + self.b[1]) / 2)


def min_width(pcb: Path) -> int:
    """The board's minimum connection width in nm, as KiCad's DRC tests it;
    0 when it tests none (no min_connection, or connection_width set to
    ignore). A custom connection_width rule is refused: which of several
    minimums applies to a neck is the rules engine's, which kforge does not
    run."""
    pcb = Path(pcb)
    dru = pcb.with_suffix(".kicad_dru")
    if dru.is_file():
        for rule in _parse(dru.read_text()).all("rule"):
            if any(
                c.atoms()[:1] == ["connection_width"] for c in rule.all("constraint")
            ):
                raise ForgeError(
                    f"{dru.name} sets a connection_width rule; kforge checks "
                    "connection width against the board's minimum alone, so it "
                    "cannot tell which minimum a neck falls under"
                )
    pro = pcb.with_suffix(".kicad_pro")
    if not pro.exists():
        return 0
    ds = json.loads(pro.read_text()).get("board", {}).get("design_settings", {})
    if ds.get("rule_severities", {}).get("connection_width") == "ignore":
        return 0
    mm = ds.get("rules", {}).get("min_connection", 0.0)
    return round(float(mm) * 1_000_000) if isinstance(mm, (int, float)) else 0


def flag_width(min_nm: int, max_error: int) -> int:
    """The width KiCad's search flags a neck under: the minimum less twice
    its epsilon (the DRC epsilon, the board's arc error and the extra
    clearance), a neck in a fill being that much off on each side."""
    return min_nm - 2 * (DRC_EPSILON + max_error + EXTRA_CLEARANCE_NM)


@dataclass
class Found:
    """The necks on some nets: `necks` as KiCad's search reports them, met
    from where kforge's outline starts, and `pairs` every one it could
    report from wherever KiCad's starts (kforge.model.necks.neck_pairs)."""

    necks: list[BoardNeck]
    pairs: set[BoardNeck]
    outlines: dict[tuple[str, str], list[list[Point]]] = field(default_factory=dict)


def necks(pcb: Path, nets: set[str] | list[str]) -> Found:
    """The necks under the board's minimum connection width in the nets'
    copper, on every copper layer, as KiCad's check finds them
    (kforge.board.neck_copper). In a fixed order; each neck's ends in
    order, so a pair met from either end is one."""
    from kforge.board import neck_copper

    pcb = Path(pcb)
    least = min_width(pcb)
    if least <= 0 or not nets:
        return Found([], set())
    sets = [(n, layer) for n in sorted(nets) for layer in _Board(pcb).order]
    d = neck_copper(pcb, sets)
    limit = flag_width(least, d["max_error"])
    out = Found([], set())
    for (net, layer), s in zip(sets, d["sets"]):
        one = found_in(net, layer, s["chains"], limit)
        out.necks += one.necks
        out.pairs |= one.pairs
        out.outlines |= one.outlines
    return out


def found_in(net: str, layer: str, chains, limit: int) -> Found:
    """The necks narrower than limit in one net's fractured copper on one
    layer (chains of [x, y] in nm)."""
    rings = [[(p[0], p[1]) for p in chain] for chain in chains]
    found = [_neck(net, layer, k) for ring in rings for k in find_necks(ring, limit)]
    pairs = {_neck(net, layer, k) for ring in rings for k in neck_pairs(ring, limit)}
    return Found(found, pairs | set(found), {(net, layer): rings})


def _neck(net: str, layer: str, k) -> BoardNeck:
    a, b = sorted((k.a, k.b))
    return BoardNeck(net, layer, a, b)


def new_necks(after: Found, before: Found) -> list[BoardNeck]:
    """The necks in after that the step made. Not one whose two ends were a
    pair before, whichever of a crowd of them the search happens to report;
    nor one whose two ends both lie on the outline before (within
    ON_OUTLINE_NM): the copper at both ends is where it was, and only the
    fracture moved, which a refill does to copper the step never touched
    (ICARUS rev A on KiCad 11: GND's bridge on In2.Cu moved, and a 0.0464 mm
    neck across it came with it)."""
    return [
        n for n in after.necks if n not in before.pairs and not _was_there(n, before)
    ]


def _was_there(neck: BoardNeck, before: Found) -> bool:
    rings = before.outlines.get((neck.net, neck.layer), [])
    return all(_on_outline(p, rings) for p in (neck.a, neck.b))


def _on_outline(p: Point, rings: list[list[Point]]) -> bool:
    most = ON_OUTLINE_NM * ON_OUTLINE_NM
    for ring in rings:
        for a, b in zip(ring, ring[1:] + ring[:1]):
            if (
                min(a[0], b[0]) - ON_OUTLINE_NM
                <= p[0]
                <= max(a[0], b[0]) + ON_OUTLINE_NM
                and min(a[1], b[1]) - ON_OUTLINE_NM
                <= p[1]
                <= max(a[1], b[1]) + ON_OUTLINE_NM
                and _point_sq(a, b, p) <= most
            ):
                return True
    return False


def zone_nets(pcb: Path) -> set[str]:
    """The nets with a copper zone: the board's and the footprints'."""
    board = _Board(Path(pcb))
    return {
        net
        for zone, _ in board.zones()
        if zone.first("keepout") is None and (net := board.net(zone))
    }


def fill_reach(pcb: Path) -> int:
    """How far from a track or via its own copper can shape a neck, in nm.

    In its own net's copper a neck has an end on it. In a pour of another
    net, the fill's edge keeps the clearance from it, and a fill thinner
    than its zone's min_thickness, or a thermal gap, moves the edge on: so
    the most any rule keeps apart, the thickest min_thickness and the widest
    thermal gap of any zone, and the board's arc error both ways."""
    board = _Board(Path(pcb))
    most = 0
    for zone, _ in board.zones():
        for node in (zone.first("min_thickness"), _thermal_gap(zone)):
            if node is not None and node.atoms():
                most = max(most, _nm(node.atom()))
    return Rules(Path(pcb)).reach() + most + 2 * board.max_error


def _thermal_gap(zone):
    fill = zone.first("fill")
    return fill.first("thermal_gap") if fill is not None else None


def near(group: dict, neck: BoardNeck, reach: int) -> bool:
    """Whether a group a step added or widened (its "via" centre and
    "radius", its "track" ends and "half" its width, in nm) comes within
    reach of the neck: whether it could have made it."""
    if group.get("via"):
        p = (group["via"][0], group["via"][1])
        if _seg_dist(neck.a, neck.b, p, p) <= group.get("radius", 0) + reach:
            return True
    if group.get("track"):
        ax, ay, bx, by = group["track"]
        if group.get("layer") not in (None, neck.layer):
            return False
        d = _seg_dist(neck.a, neck.b, (ax, ay), (bx, by))
        return d <= group.get("half", 0) + reach
    return False


def names_via(at: Point, radius: int, neck: BoardNeck, min_nm: int) -> bool:
    """Whether KiCad's finding for the neck names a via there: every item
    within the minimum width of the neck's midpoint is one
    (BOARD_ITEM::HitTest with that accuracy)."""
    mx, my = neck.at
    return math.dist((mx, my), at) <= radius + min_nm


def unexplained(
    violations: list[dict], found: Found, aliases: dict[str, str]
) -> list[str]:
    """Each connection_width finding in KiCad's report that no neck kforge
    finds accounts for (same net and layer, the width KiCad prints to
    within its rounding), as words. Any pair KiCad's search could report
    accounts for one: which of a crowd it reports changes from run to run."""
    out = []
    for v in violations:
        if v.get("type") != "connection_width":
            continue
        m = _NECK_RE.search(v.get("description", ""))
        nets = sorted(
            {
                n
                for i in v.get("items", [])
                for n in _NET_RE.findall(i.get("description", ""))
            }
        )
        if m is None or len(nets) != 1:
            out.append(v.get("description", "a connection_width finding"))
            continue
        layer = aliases.get(m.group(3), m.group(3))
        actual = float(m.group(2)) * 1_000_000
        if not any(
            k.net == nets[0] and k.layer == layer and abs(k.width - actual) < 600
            for k in found.pairs
        ):
            out.append(f"{nets[0]} on {layer}, {m.group(2)} mm wide")
    return out


def drc_nets(violations: list[dict]) -> set[str]:
    """The nets KiCad's connection_width findings name."""
    return {
        n
        for v in violations
        if v.get("type") == "connection_width"
        for i in v.get("items", [])
        for n in _NET_RE.findall(i.get("description", ""))
    }


def _seg_dist(a: Point, b: Point, c: Point, d: Point) -> float:
    """The distance between segments ab and cd."""
    return math.sqrt(_seg_sq(a, b, c, d))


# --- up front ------------------------------------------------------------------


class Local:
    """Whether new copper would make a neck in its own net, asked of the
    board as a step holds it (kforge.board.clearance.Copper), before anything
    is written: the net's copper on the layer round the new track or via,
    merged with and without it, searched as KiCad searches it. A neck the
    new copper takes part in, as KiCad's finding would name it (within the
    minimum width of the neck's midpoint), is one it makes.

    The fill is the one saved in the board. A step's own net's pour is
    refilled round what it adds, but its edge keeps to the other nets'
    copper, so a track that grazes it there grazes it after the refill too.
    The check after the refill (necks, new_necks) has the last word."""

    def __init__(self, copper) -> None:
        self.copper = copper
        self.board = copper.board
        self.min_nm = min_width(copper.pcb)
        self.limit = flag_width(self.min_nm, self.board.max_error)
        self._fills: dict[tuple[str, str], list[Polygon]] = {}

    def made(self, net: str, layer: str, add: list[dict], drop=()) -> bool:
        """Whether adding the tracks and vias in `add` ({"track": (a, b,
        width)} or {"via": (at, width)}) to net's copper on layer, with the
        items in `drop` gone, makes a neck there."""
        if self.min_nm <= 0 or self.limit <= 0 or not net:
            return False
        new = [self._poly(g) for g in add]
        box = _box_of([p for poly in new for p in poly[0]])
        window = (box[0] - WINDOW_NM, box[1] - WINDOW_NM,
                  box[2] + WINDOW_NM, box[3] + WINDOW_NM)  # fmt: skip
        have = self._copper(net, layer, window, drop)
        before = set(self._necks(have))
        after = self._necks(have + new)
        reach = self.min_nm
        return any(k not in before and _touches(k, add, reach) for k in after)

    def _poly(self, g: dict) -> Polygon:
        if "track" in g:
            a, b, width = g["track"]
            return [_oval(a, b, width, ARC_HIGH_DEF, True)]
        at, width = g["via"]
        return [_circle(at, width // 2, ARC_HIGH_DEF, True)]

    def _copper(self, net: str, layer: str, window, drop) -> list[Polygon]:
        """net's copper on layer that comes into the window, as the
        connection-width check draws each item (copper.py), the fill cut to
        the window."""
        board = self.board
        out: list[Polygon] = []
        for item in self.copper.near(window, layer):
            if item in drop or not item.connected or item.net != net:
                continue
            if item.flashes is not None and layer not in item.flashes:
                continue
            if item.kind == "pad" and item.source is not None:
                fp, pad = item.source
                out += board.pad_polys(fp, pad, ARC_HIGH_DEF, True)
            elif item.kind in ("track", "arc") and item.node is not None:
                out.append([board.track_ring(item.node, ARC_HIGH_DEF, True)])
            elif item.kind == "track":
                seg = item.shapes[0]
                out.append([_oval(seg.a, seg.b, seg.width, ARC_HIGH_DEF, True)])
            elif item.kind == "via":
                circle = item.shapes[0]
                out.append([_circle(circle.c, circle.r, ARC_HIGH_DEF, True)])
        out += self._fill(net, layer, window)
        return out

    def _fill(self, net: str, layer: str, window) -> list[Polygon]:
        key = (net, layer)
        if key not in self._fills:
            board = self.board
            self._fills[key] = [
                poly
                for zone, owner in board.zones()
                if board.net(zone) == net
                for poly in board.fill(zone, layer, owner)
            ]
        x0, y0, x1, y1 = window
        rect = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        out: list[Polygon] = []
        for poly in self._fills[key]:
            ring = poly[0]
            b = _box_of(ring)
            if b[2] < x0 or b[0] > x1 or b[3] < y0 or b[1] > y1:
                continue
            c = pyclipper.Pyclipper()
            c.AddPath(rect, pyclipper.PT_CLIP, True)
            c.AddPath(ring, pyclipper.PT_SUBJECT, True)
            for r in c.Execute(
                pyclipper.CT_INTERSECTION, pyclipper.PFT_NONZERO, pyclipper.PFT_NONZERO
            ):
                if len(r) > 2:
                    out.append([[tuple(p) for p in r]])
        return out

    def _necks(self, polys: list[Polygon]) -> list[tuple[Point, Point]]:
        found = []
        for ring in _fractured(polys):
            for k in find_necks(ring, self.limit):
                found.append((k.a, k.b))
        return found


def _touches(neck: tuple[Point, Point], add: list[dict], reach: int) -> bool:
    """Whether KiCad's finding for the neck would name one of the new items:
    one within reach of its midpoint."""
    (ax, ay), (bx, by) = neck
    mid = ((ax + bx) // 2, (ay + by) // 2)
    for g in add:
        if "track" in g:
            a, b, width = g["track"]
            d = _seg_dist(a, b, mid, mid)
            if d <= width / 2 + reach:
                return True
        else:
            at, width = g["via"]
            if math.dist(at, mid) <= width / 2 + reach:
                return True
    return False


def _box_of(points) -> tuple[int, int, int, int]:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)
