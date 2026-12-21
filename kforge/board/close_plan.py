"""The stubs route adds to close a pad the router left open, decided from
kforge's own reading of the board.

Freerouting 2.4.1 cannot end a connection in the middle of an existing
track. A connection that lands on a track starts at the centre of gravity
of the track's shape within the search room
(FoundConnectionLocator.calculateStartingPoint, autoroute/path/
FoundConnectionLocator.java: "not yet optimal for starting points on
traces"), which on a straight track is its middle. But a trace touches
another only at a corner (Trace.getNormalContacts, board/model/items/
Trace.java), so the new trace has no contact at that end, and the
inserter removes it as a stub. Each pass finds the same connection and
drops it again. On MRBP v3 (2026-12-21) R8:1's SDA stub to the locked
hand route below it was never laid; Freerouting's trace log showed, in
every pass:

    compare_trace_connection_item_raw net=10, ... start=(473000,-223600),
        end=(471800,-216100)
    compare_trace_stub_found net=10, ... startContacts=0, endContacts=1

(473000 is the middle of the 0.24 mm track from 471800 to 474200.)
Cutting the track into pieces moves the landing to the middle of a
piece, so that does not help.

So after the router, for each net it routed that kforge's connectivity
still shows open, a pad of a cluster apart from the rest gets one
straight stub on a layer the pad flashes on, at its net class's track
width, from the pad's centre to the nearest point of a track of the same
net in another cluster: the shortest first. A stub is kept only if it
clears every rule kforge checks (kforge.board.clearance) and makes no
neck (kforge.board.connection_width); the step then holds it to KiCad's
DRC. No vias, no bends. A pad left open is named.

A stub closes only a gap no other net could use: one narrower than a
track of the net's class with its class clearance on both sides. Wider,
the gap is routing space, and what crosses it is the router's call or a
person's, not a contact the router missed. From the pad's centre to the
point on the track, that is the cap (_cap): the pad's half-extent along
the stub, twice the clearance, the class track width and the track's half
width. On MRBP R8:1 (0.54 x 0.64 mm pad, 0.15 mm clearance and track, a
0.15 mm track below) it is 0.32 + 0.30 + 0.15 + 0.075 = 0.845 mm, over
the 0.75 mm the stub needs. A pad whose nearest track is farther is named
with the length.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from kforge.board.clearance import Copper, Item
from kforge.board.connection_width import Local
from kforge.board.connectivity import clusters
from kforge.board.copper import _moved, _rot
from kforge.board.edits import AddTrack

Point = tuple[int, int]


@dataclass
class ClosePlan:
    edits: list[AddTrack] = field(default_factory=list)
    # Each stub as a group for the DRC check after: {"label", "net",
    # "via": None, "track": (ax, ay, bx, by), "layer", "half"}.
    added: list[dict] = field(default_factory=list)
    # The pads still apart from the rest of their net, as "REF:NUMBER",
    # with how far the nearest track is when that is over the cap.
    open: list[str] = field(default_factory=list)


def plan_close(pcb: Path, nets: list[str]) -> ClosePlan:
    """The stubs that close nets' open pads, and the pads they cannot."""
    copper = Copper(pcb)
    found = clusters(copper, nets)
    local = Local(copper)
    plan = ClosePlan()
    for net in nets:
        groups = [c for c in found[net] if c.in_ratsnest]
        if len(groups) < 2:
            continue
        parent = list(range(len(groups)))

        width = copper.rules.track_width(net)
        clearance = copper.rules.netclass(net)[1]
        # A pad's nearest track over the cap, named only when no track
        # was within it: a stub refused for a rule is not about length.
        over: dict[str, tuple[float, float]] = {}
        within: set[str] = set()
        for length, i, j, pad, a, b, layer, half in _candidates(groups):
            if _root(parent, i) == _root(parent, j):
                continue
            cap = _cap(pad, a, b, clearance, width, half)
            if length > cap:
                over.setdefault(pad.name, (length, cap))
                continue
            within.add(pad.name)
            t = copper.candidate(a, b, width, layer, net)
            if copper.blocker(t) is not None:
                continue
            if local.made(net, layer, [{"track": (a, b, width)}]):
                continue
            plan.edits.append(AddTrack(a, b, width, layer, net))
            plan.added.append(
                {"label": pad.name, "net": net, "via": None, "layer": layer,
                 "track": (*a, *b), "half": width // 2}
            )  # fmt: skip
            copper.replace(None, copper.track_item(t))
            parent[_root(parent, i)] = _root(parent, j)
        main = _root(
            parent, max(range(len(groups)), key=lambda k: len(groups[k].items))
        )
        for k, g in enumerate(groups):
            if _root(parent, k) != main:
                plan.open += [
                    _named(x.name, net, None if x.name in within else over.get(x.name))
                    for x in g.items
                    if x.kind == "pad"
                ]
    return plan


def _named(pad: str, net: str, over: tuple[float, float] | None) -> str:
    if over is None:
        return pad
    length, cap = over
    return f"{pad} ({length / 1e6:.3f} mm to {net}'s track, over {cap / 1e6:.3f})"


def _cap(pad: Item, a: Point, b: Point, clearance: int, width: int, half: int) -> float:
    """The longest stub from the pad's centre a to b on a track of half
    width `half` that closes only a gap no other net could use (see the
    module's docstring): the pad's half-extent towards b, measured on the
    box that holds its copper, then a class track with its clearance on
    both sides, then the track's half width."""
    length = math.dist(a, b)
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    x0, y0, x1, y1 = pad.box
    reach = max((x - a[0]) * ux + (y - a[1]) * uy for x in (x0, x1) for y in (y0, y1))
    return reach + 2 * clearance + width + half


def _root(parent: list[int], i: int) -> int:
    while parent[i] != i:
        i = parent[i]
    return i


def _candidates(groups) -> list[tuple]:
    """Every stub from a pad of one cluster to the nearest point of a
    straight track of another on a layer the pad flashes on, shortest
    first: (length, pad's cluster, track's cluster, pad, start, end, layer,
    the track's half width)."""
    out = []
    for i, g in enumerate(groups):
        for pad in (x for x in g.items if x.kind == "pad" and x.source is not None):
            at = _centre(pad)
            for j, h in enumerate(groups):
                if j == i:
                    continue
                for track in (x for x in h.items if x.kind == "track"):
                    (layer,) = track.layers
                    flashes = pad.flashes if pad.flashes is not None else pad.layers
                    if layer not in flashes:
                        continue
                    seg = track.shapes[0]
                    end = _nearest(seg.a, seg.b, at)
                    if end != at:
                        out.append(
                            (math.dist(at, end), i, j, pad, at, end, layer,
                             seg.width // 2)
                        )  # fmt: skip
    out.sort(key=lambda c: (c[0], c[3].name, c[5]))
    return out


def _centre(pad: Item) -> Point:
    """The pad's position on the board, as clearance.Copper places it."""
    assert pad.source is not None
    fp, p = pad.source
    return _moved(fp.pos, _rot(p.pos, fp.rot))


def _nearest(a: Point, b: Point, p: Point) -> Point:
    """The point of the segment a-b nearest p, to the nanometre."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return a
    u = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2
    u = max(0.0, min(1.0, u))
    return (round(a[0] + u * dx), round(a[1] + u * dy))
