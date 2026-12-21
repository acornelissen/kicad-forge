"""What board fixvias changes, decided from kforge's own reading of the board.

Every through via grows to its net class's via where it is smaller. A via
whose centre sits in an SMD pad, whose ring reaches one on a board not
declared for via-in-pad, that KiCad's DRC names in a spacing or size
finding or would name in a neck's (near a neck kforge finds), or that would
collide where it is once grown, moves to the nearest spot round it where
KiCad's DRC would pass it (kforge.board.clearance), its ring keeps clear of
every SMD pad, and it makes no neck in its net's copper
(kforge.board.connection_width); a track joins it there from each track
end and pad it met. A via that finds no spot stays (at its own size if it
cannot grow there), or on a plane net is taken out for stitch to join
again.

The result is a list of kforge.board.edits primitives for a backend to
carry out, and what to report.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from kforge.board.clearance import (
    MASK_NM,
    Circle,
    Copper,
    Item,
    Seg,
    pad_reaches,
)
from kforge.board.connection_width import BoardNeck, Local, min_width, names_via
from kforge.board.copper import _moved, _rot
from kforge.board.edits import AddTrack, Edit, Remove, SetVia
from kforge.model.from_pcb import _via_protection_declared

Point = tuple[int, int]

STEP_NM = 50_000  # the search's rings, and its spots along each
JOIN_NM = 250_000  # a track joining a pad the via sat in or touched


@dataclass
class Plan:
    edits: list[Edit] = field(default_factory=list)
    changed: int = 0
    unplaced: list[str] = field(default_factory=list)


def around(centre: Point, start: int, stop: int):
    """Spots round centre, nearest first: rings STEP_NM apart, each tried
    every STEP_NM of its length (at least sixteen times), so no spot is
    more than about 0.035 mm from one tried."""
    d = start
    while d <= stop:
        n = max(16, math.ceil(2 * math.pi * d / STEP_NM))
        for k in range(n):
            a = 2 * math.pi * k / n
            yield int(centre[0] + d * math.cos(a)), int(centre[1] + d * math.sin(a))
        d += STEP_NM


def _half(pad: Item) -> int:
    """Half a pad's larger side."""
    assert pad.source is not None
    return max(pad.source[1].size) // 2


def plan_fixvias(
    pcb: Path,
    flagged: list[tuple[int, int]],
    floor_nm: int = 0,
    search_nm: int = 3_000_000,
    plane_nets: tuple[str, ...] = (),
    necks: list[BoardNeck] | tuple = (),
) -> Plan:
    """The edits that fix the board's through vias. `flagged`: the spots of
    the vias KiCad's DRC names in a spacing or size finding; `necks`: the
    necks on the board, kforge's (connection_width.necks), for the vias a
    neck's finding would name; floor_nm: a floor on every copper clearance,
    on top of the board's rules."""
    copper = Copper(pcb)
    local = Local(copper)
    least = min_width(pcb) if necks else 0
    plan = Plan()
    in_pad_ok = _via_protection_declared(copper.board.root)
    vias = [i for i in copper.items if i.kind == "via"]
    # pcbnew's board.Add put each new track first among the tracks, so the
    # old step met them before the board's own, the last made first.
    added: list[Item] = []
    for via in vias:
        node = via.node
        if node is None or (
            node.atoms() and node.atom() in ("blind", "buried", "micro")
        ):
            # A microvia or blind via is sized by its own rule and sits in
            # its pad on purpose (HDI); the net class's via is a through via.
            continue
        assert via.hole is not None
        old = via.hole.a
        net = via.net
        pad_nm, drill_nm = copper.rules.via_size(net)
        width = max(pad_nm, _width(node))
        drill = max(drill_nm, via.hole.width)
        resized = width != _width(node) or drill != via.hole.width
        # A via grown where it is is checked as a new one would be.
        grows = not resized or _fits(copper, via, old, width, drill, floor_nm)
        here = copper.smd_pads_near(Circle(old, width // 2).box())
        host = [p for p in here if pad_reaches(p, old, 0)]
        touch = (
            []
            if in_pad_ok
            else [p for p in here if p not in host and pad_reaches(p, old, width // 2)]
        )
        flag = any(
            abs(old[0] - x) <= 1000 and abs(old[1] - y) <= 1000 for x, y in flagged
        ) or any(names_via(old, _width(node) // 2, n, least) for n in necks)
        if not host and not touch and not flag and grows:
            # DRC, which knows every rule, decides whether a via is crowded.
            if resized:
                _move(copper, plan, via, old, width, drill)
                plan.changed += 1
            continue
        # Tracks that end at the via, by layer: their width, from the first
        # met; and the pad it sat in.
        ends: dict[str, int] = {}
        own = [i for i in copper.items if i.kind == "track" and i not in added]
        tracks = [*reversed(added), *own]
        for t in tracks:
            seg = t.shapes[0]
            if t.net == net and isinstance(seg, Seg) and old in (seg.a, seg.b):
                ends.setdefault(next(iter(t.layers)), seg.width)
        for pad in host:
            ends.setdefault(_pad_layer(pad), JOIN_NM)
        # A pad the ring touched was joined by that overlap alone: a track
        # from its centre joins it to the via's new spot.
        joins = [p for p in touch if p.net == net]
        start = max((_half(p) for p in host), default=0)
        spot = None
        for pos in around(old, start + drill // 2 + MASK_NM, start + search_nm):
            if copper.smd_pad_at_via(pos, width, drill) is not None:
                continue
            # A moved via that drops copper on layers nothing connects to is
            # taken to keep it on every layer, as what will reach it at its
            # new spot is not known yet: only ever stricter than KiCad.
            cand = copper.via_candidate(pos, width, drill, net)
            if copper.via_blocker(cand, floor=floor_nm, skip=(via,)) is not None:
                continue
            new = [(old, layer, w, host) for layer, w in ends.items()]
            new += [(_centre(p), _pad_layer(p), JOIN_NM, [p]) for p in joins]
            if all(_track_fits(copper, a, pos, w, layer, net, skip, floor_nm)
                   for a, layer, w, skip in new) and not _necks(
                local, via, pos, width, new
            ):  # fmt: skip
                spot = pos, new
                break
        if spot is not None:
            pos, new = spot
            _move(copper, plan, via, pos, width, drill)
            for a, layer, w, _ in new:
                t = copper.candidate(a, pos, w, layer, net)
                item = copper.track_item(t)
                copper.replace(None, item)
                added.append(item)
                plan.edits.append(AddTrack(a, pos, w, layer, net))
            plan.changed += 1
            continue
        own_pad = host and all(p.net == net for p in host)
        if own_pad and in_pad_ok and not flag and grows:
            # Nowhere better, and the build allows via-in-pad: keep it.
            if resized:
                _move(copper, plan, via, old, width, drill)
                plan.changed += 1
            continue
        if net in plane_nets:
            # A plane net's via only reaches the plane: take it out, and
            # stitch joins the pad or track end to the plane again.
            copper.replace(via, None)
            plan.edits.append(Remove((via.uuid,)))
            plan.changed += 1
            continue
        if resized and grows:
            _move(copper, plan, via, old, width, drill)
            plan.changed += 1
        plan.unplaced.append(f"{net} via at {old[0] / 1e6:.2f},{old[1] / 1e6:.2f}")
    return plan


def _width(node) -> int:
    size = node.first("size")
    return round(float(size.atom()) * 1e6) if size is not None and size.atoms() else 0


def _centre(pad: Item) -> Point:
    """The pad's position on the board, as pcbnew's GetPosition gives it."""
    assert pad.source is not None
    fp, p = pad.source
    return _moved(fp.pos, _rot(p.pos, fp.rot))


def _pad_layer(pad: Item) -> str:
    return "F.Cu" if "F.Cu" in pad.layers else "B.Cu"


def _move(
    copper: Copper, plan: Plan, via: Item, at: Point, width: int, drill: int
) -> None:
    cand = copper.via_candidate(at, width, drill, via.net)
    cand.flashes = via.flashes or frozenset(via.layers)
    cand.layers = tuple(n for n in copper.board.order if n in via.layers)
    item = copper.via_item(cand, via.uuid, via.node)
    copper.replace(via, item)
    plan.edits.append(SetVia(via.uuid, at, width, drill))


def _fits(
    copper: Copper, via: Item, at: Point, width: int, drill: int, floor: int
) -> bool:
    """Whether the via, at this size, would collide with nothing at `at`,
    on the layers it has now."""
    cand = copper.via_candidate(at, width, drill, via.net)
    cand.flashes = via.flashes or frozenset(via.layers)
    cand.layers = tuple(n for n in copper.board.order if n in via.layers)
    return copper.via_blocker(cand, floor=floor, skip=(via,)) is None


def _necks(local: Local, via: Item, at: Point, width: int, new: list) -> bool:
    """Whether the via at `at`, with the tracks that join it there, would
    make a neck in its net's copper on any layer it flashes."""
    for layer in sorted(via.flashes or via.layers):
        add: list[dict] = [{"via": (at, width)}]
        add += [{"track": (a, at, w)} for a, lay, w, _ in new if lay == layer]
        if local.made(via.net, layer, add, drop=(via,)):
            return True
    return False


def _track_fits(
    copper: Copper,
    a: Point,
    b: Point,
    width: int,
    layer: str,
    net: str,
    skip,
    floor: int,
) -> bool:
    t = copper.candidate(a, b, width, layer, net)
    return copper.blocker(t, floor=floor, skip=tuple(skip)) is None
