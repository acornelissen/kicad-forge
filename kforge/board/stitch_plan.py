"""What board stitch adds, decided from kforge's own reading of the board.

stitch joins a plane net's stranded copper to its plane. All of it is
decided here, from the board file, so the same board gets the same edits:

  * Which copper is stranded (stranded): every cluster of the net's
    ratsnest, as kforge.board.connectivity reads KiCad's joins, but the
    plane's, the one holding the most pour. Each is one target: its first
    pad or track end, with the rest of its pads and track ends to try in
    turn. KiCad's DRC only checks that reading
    (connectivity.check_against_drc).
  * From a target, the pads and track ends joined to it on its layer are
    found (the island), and from each in turn, the target first: a
    straight track to the nearest via or SMD pad of its net, not of its
    own cluster, within reach that KiCad's DRC would pass, else a via on the
    nearest spot round it where DRC would pass the via and its track
    (kforge.board.clearance) and the via's ring keeps clear of every SMD
    pad; neither may make a neck in the net's copper
    (kforge.board.connection_width). A board declared for via-in-pad may,
    as a last resort, take a via in one of the island's own pads.
  * A pad named on the command line gets a via of its own beside it, or
    at its centre (in_pad, a plugged and capped build only).
  * Once the pours are refilled, every outer-layer pour island of the
    nets that holds no via of its net gets one (plan_islands).

The result is kforge.board.edits primitives for a backend to carry out,
and what each group added was for, so the check after the refill can take
a group out again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.board.clearance import Circle, Copper, Item, Seg, _inside, collide_circle
from kforge.board.connection_width import Local
from kforge.board.connectivity import Cluster, clusters
from kforge.board.copper import _on, _xy
from kforge.board.edits import AddTrack, AddVia, Edit
from kforge.board.fixvias_plan import (
    STEP_NM,
    _centre,
    _half,
    _pad_layer,
    around,
)
from kforge.model.from_pcb import _via_protection_declared

Point = tuple[int, int]

HIT_NM = 50_000  # how near a point must come to a track or pad to touch it
ISLAND_MAX = 64  # pads and track ends an island search collects at most
# The label's tail on a via put in an exposed pad (kforge.board.stitch).
EXPOSED = " (exposed pad)"
NOT_DECLARED = (
    " (exposed pad: needs plugged and capped vias; declare them in the board setup)"
)
GRID_NM = 250_000  # the spots tried in a pour island, a grid this far apart


@dataclass
class Plan:
    edits: list[Edit] = field(default_factory=list)
    # Each group added: {"label", "net", "via": [x, y] | None, "radius",
    # "track": [ax, ay, bx, by] | None, "layer", "half" its width}, in nm, as
    # kforge.board._checked and _remove read them.
    added: list[dict] = field(default_factory=list)
    unplaced: list[str] = field(default_factory=list)


class _Stitcher:
    """The board as stitch sees it while it adds: kforge's copper, and its
    tracks and vias in the order pcbnew's GetTracks gave them (each one
    added first), which decides which of two equal choices is taken."""

    def __init__(
        self,
        copper: Copper,
        via: tuple[int, int] | None,
        width: int | None,
        floor: int,
    ) -> None:
        self.copper = copper
        # Given sizes hold for every net; None takes each net's class's.
        self.via = via
        self.width = width
        self.floor = floor
        self.in_pad_ok = _via_protection_declared(copper.board.root)
        self.routed = [i for i in copper.items if i.kind in ("track", "arc", "via")]
        self.pads = [i for i in copper.items if i.kind == "pad"]
        self.local = Local(copper)
        self.plan = Plan()

    # --- what is there

    def footprint_pads(self, ref: str, number: str) -> list[Item]:
        """Every pad with that number of the first footprint with that
        reference, as FindFootprintByReference finds it."""
        fp = next((f for f in self.copper.board.footprints if f.ref == ref), None)
        return [
            p
            for p in self.pads
            if p.source is not None
            and p.source[0] is fp
            and p.source[1].number == number
        ]

    def vias(self, net: str) -> list[Point]:
        return [_at(v) for v in self.routed if v.kind == "via" and v.net == net]

    def island(self, net: str, layer: str, start: Point) -> list[tuple[Point, int]]:
        """Every pad and track end joined to start by net's straight tracks
        and pads on layer, as (point, half the pad's larger side): a track
        end's is 0. At most ISLAND_MAX, an end once for each track met."""
        tracks = [
            t for t in self.routed
            if t.kind == "track" and t.net == net and layer in t.layers
        ]  # fmt: skip
        pads = [p for p in self.pads if p.net == net and layer in p.layers]
        todo: list[Point] = [start]
        out: list[tuple[Point, int]] = []
        seen: set[int] = set()
        while todo and len(out) < ISLAND_MAX:
            q = todo.pop()
            for t in tracks:
                if id(t) not in seen and _touches(t, q, HIT_NM):
                    seen.add(id(t))
                    for e in _ends(t):
                        todo.append(e)
                        out.append((e, 0))
            for p in pads:
                if id(p) not in seen and _touches(p, q, HIT_NM):
                    seen.add(id(p))
                    out.append((_centre(p), _half(p)))
                    todo.extend(
                        e for t in tracks for e in _ends(t) if _touches(p, e, 0)
                    )
        return out

    def via_of(self, net: str) -> tuple[int, int]:
        """The (ring width, drill) of a via of net."""
        if self.via:
            return self.via
        width, drill = self.copper.rules.via_size(net)
        if width <= 0 or drill <= 0:
            raise ForgeError(
                f"stitch: {net}'s net class gives a via of 0 mm; set the class's"
                " via in the board setup"
            )
        return width, drill

    def width_of(self, net: str) -> int:
        if self.width:
            return self.width
        width = self.copper.rules.track_width(net)
        if width <= 0:
            # A board imported from elsewhere can carry one (IDEN45's timer).
            raise ForgeError(
                f"stitch: {net}'s net class gives a track width of 0 mm; give"
                " --track, or set the class's track width"
            )
        return width

    # --- what fits

    def via_blocker(self, at: Point, net: str, in_pad: bool = False) -> str | None:
        """What stops a via of net at `at`, or None. Its ring and hole also
        keep off every SMD pad, own net included: a via in a pad's mask
        opening wicks paste, and a ring lapping into one leaves the hole
        under a sliver of mask (PCB-VIAPAD). in_pad lets it sit in a pad of
        its own net, on a board declared for via-in-pad."""
        own = net if in_pad and self.in_pad_ok else None
        width, drill = self.via_of(net)
        pad = self.copper.smd_pad_at_via(at, width, drill, own)
        if pad is not None:
            return pad.name
        cand = self.copper.via_candidate(at, width, drill, net)
        return self.copper.via_blocker(cand, floor=self.floor)

    def track_fits(self, a: Point, b: Point, layer: str, net: str) -> bool:
        t = self.copper.candidate(a, b, self.width_of(net), layer, net)
        return self.copper.blocker(t, floor=self.floor) is None

    def makes_neck(
        self, net: str, track: tuple[Point, Point, str], via: Point | None = None
    ) -> bool:
        """Whether the track, and the via at its end, would make a neck in
        net's copper (kforge.board.connection_width): a track that grazes
        a pad of its own net does (dyad.ink main, J5:9's join beside
        J5:10's corner)."""
        a, b, layer = track
        new: dict = {"track": (a, b, self.width_of(net))}
        ring: dict | None = None if via is None else {"via": (via, self.via_of(net)[0])}
        if self.local.made(net, layer, [new] + ([ring] if ring else [])):
            return True
        return ring is not None and any(
            self.local.made(net, other, [ring])
            for other in self.copper.board.order
            if other != layer
        )

    # --- adding

    def add(
        self,
        net: str,
        label: str,
        via: Point | None = None,
        track: tuple[Point, Point, str] | None = None,
    ) -> None:
        """Add a track, a via, or both, as one group. Each goes first among
        the tracks, as pcbnew's board.Add put it, the track then the via."""
        group: dict = {"label": label, "via": None, "track": None, "net": net}
        if track is not None:
            a, b, layer = track
            w = self.width_of(net)
            t = self.copper.candidate(a, b, w, layer, net)
            item = self.copper.track_item(t)
            self.copper.replace(None, item)
            self.routed.insert(0, item)
            self.plan.edits.append(AddTrack(a, b, w, layer, net))
            group.update(track=[a[0], a[1], b[0], b[1]], layer=layer, half=w // 2)
        if via is not None:
            width, drill = self.via_of(net)
            cand = self.copper.via_candidate(via, width, drill, net)
            item = self.copper.via_item(cand)
            self.copper.replace(None, item)
            self.routed.insert(0, item)
            self.plan.edits.append(AddVia(via, width, drill, net))
            group.update(via=[via[0], via[1]], radius=width // 2)
        self.plan.added.append(group)


def stranded(pcb: Path, nets: list[str]) -> tuple[list[dict], dict[str, list[Cluster]]]:
    """The nets' stranded copper as plan_stitch's targets, and the
    clusters they come from. A net's plane is the cluster of its ratsnest
    holding the most of its pour by area; where none holds any, the
    largest pour island nothing else reaches yet; the first in the
    board's order on a tie. Every cluster of the net's ratsnest but the
    plane is stranded, unless it is pour alone, which plan_islands joins.
    A net with no pour has no plane: every cluster is stranded where it
    has two or more."""
    found = clusters(Copper(pcb), nets)
    targets: list[dict] = []
    for net in nets:
        rank = []
        for c in found[net]:
            area = sum(_area(i.ring) for i in c.islands)
            rank.append((c.in_ratsnest and area > 0, area))
        plane = found[net][rank.index(max(rank))] if rank and max(rank)[1] else None
        cs = [c for c in found[net] if c.in_ratsnest and c is not plane]
        if plane is None and len(cs) < 2:
            continue
        for c in cs:
            starts = _starts(c, net)
            if starts:
                first, *then = starts
                first["then"] = then
                first["cluster"] = sorted(i.uuid for i in c.items if i.uuid)
                targets.append(first)
    return targets, found


def plan_stitch(
    pcb: Path,
    targets: list[dict],
    via: tuple[int, int] | None,
    width: int | None,
    search_nm: int,
    have_nm: int,
    floor_nm: int = 0,
) -> Plan:
    """What joins each target to its plane. `targets` as kforge.board.stitch
    makes them: a stranded pad ("pad": ref, pad, net, and the pad's uuid,
    which picks it where two share a number), a stranded track end or via
    ("point": x, y in mm, net, and its layer), or a pad named to get a via
    beside it ("near_pad") or in it ("in_pad"). A stranded target may
    carry its cluster's other pads and track ends to try in turn ("then")
    and its items' uuids ("cluster"), copper a track to joins nothing.
    `via` is (ring width, drill)
    and `width` the track width, for every net; None takes each net's
    class's, as the router and DRC take it. floor_nm a floor on every copper clearance, on top of the board's
    rules."""
    s = _Stitcher(Copper(pcb), via, width, floor_nm)
    for target in targets:
        if target["kind"] == "exposed_pad":
            _exposed(s, target)
        elif target["kind"] in ("near_pad", "in_pad"):
            _named(s, target, search_nm, have_nm)
        else:
            _cluster(s, target, search_nm)
    return s.plan


def _cluster(s: _Stitcher, target: dict, reach: int) -> None:
    """Join a stranded cluster from the target, else from each of its
    other pads and track ends (`then`) that no try has met yet, in turn."""
    label = _label(target)
    own = set(target.get("cluster", ()))
    tried: set[Point] = set()
    for t in [target, *target.get("then", [])]:
        start = _start_of(s, t)
        if start is None or start[0] in tried:
            continue
        placed, met = _stranded(s, t["net"], label, *start, reach, own)
        if placed:
            return
        tried |= met
    s.plan.unplaced.append(label)


def _label(target: dict) -> str:
    if target["kind"] == "pad":
        return target["ref"] + ":" + target["pad"]
    return f"{target['net']}@{target['x']:.2f},{target['y']:.2f}"


def _start_of(s: _Stitcher, target: dict) -> tuple[Point, int, str] | None:
    """Where a stitch starts from: the target's centre, half its pad's
    larger side (0 for a track end), and its layer; None for a pad the
    board does not have."""
    if target["kind"] == "pad":
        # By its id where the target has one: a connector's shield pads
        # can share a number and be stranded apart.
        pads = (
            [p for p in s.pads if p.uuid == target["uuid"]]
            if target.get("uuid")
            else s.footprint_pads(target["ref"], target["pad"])
        )
        if not pads:
            return None
        return _centre(pads[0]), _half(pads[0]), _pad_layer(pads[0])
    centre = (round(target["x"] * 1e6), round(target["y"] * 1e6))
    if target.get("layer"):
        return centre, 0, target["layer"]
    # The layer of the first track or via of the net there: a via's is
    # the top layer, as PCB_VIA::GetLayer gives it.
    for t in s.routed:
        if t.net == target["net"] and _touches(t, centre, HIT_NM):
            return centre, 0, "F.Cu" if t.kind == "via" else next(iter(t.layers))
    return centre, 0, "F.Cu"


def _stranded(
    s: _Stitcher,
    net: str,
    label: str,
    centre: Point,
    half: int,
    layer: str,
    reach: int,
    own: set[str],
) -> tuple[bool, set[Point]]:
    """Join the island at centre to copper of its net beyond its cluster
    (`own`, its items' ids): whether it was, and the points it met."""
    # The start may be boxed in (a pad row) while another end of its
    # island has room. Search from every pad and track end of the island,
    # the start first.
    anchors = [(centre, half)] + [
        a for a in s.island(net, layer, centre) if a[0] != centre
    ]
    members = {a for a, _ in anchors}
    # Same-net copper already close by, a via or another SMD pad, and not
    # of the cluster itself: a straight track to it, when clear.
    near = [
        _at(v) for v in s.routed
        if v.kind == "via" and v.net == net and v.uuid not in own
    ] + [
        _centre(p) for p in s.pads
        if p.net == net and p.hole is None and layer in p.layers
        and _centre(p) not in members and p.uuid not in own
    ]  # fmt: skip
    for a, _ in anchors:

        def dist(p: Point, a: Point = a) -> float:
            return ((p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2) ** 0.5

        for q in sorted((q for q in near if 0 < dist(q) <= reach), key=dist):
            if s.track_fits(a, q, layer, net) and not s.makes_neck(net, (a, q, layer)):
                s.add(net, label, track=(a, q, layer))
                return True, members
    for a, ahalf in anchors:
        start = ahalf + s.via_of(net)[0] // 2 + STEP_NM
        for pos in around(a, start, ahalf + reach):
            if (
                s.via_blocker(pos, net) is None
                and s.track_fits(a, pos, layer, net)
                and not s.makes_neck(net, (a, pos, layer), pos)
            ):
                s.add(net, label, via=pos, track=(a, pos, layer))
                return True, members
    if s.in_pad_ok:
        # Last resort: a via in one of the island's own pads, which a
        # plugged, capped build allows.
        for p in s.pads:
            if p.hole is not None or p.net != net or layer not in p.layers:
                continue
            q = _centre(p)
            if q in members and s.via_blocker(q, net, in_pad=True) is None:
                s.add(net, label + " (in pad)", via=q)
                return True, members
    return False, members


def _exposed(s: _Stitcher, target: dict) -> None:
    """A via at the centre of an exposed pad that has none (target: ref,
    pad, the pad's centre x and y in mm, and its shorter side in mm, as
    kforge.board.stitch reads them from PCB-PLACE's own rule). A pad
    narrower than the via's ring is reported, not filled. Like a via in a
    named pad (in_pad), it goes in only on a board declared plugged and
    capped; otherwise the pad is reported with that reason."""
    label = target["ref"] + ":" + target["pad"]
    centre = (round(target["x"] * 1e6), round(target["y"] * 1e6))
    pads = [
        p
        for p in s.footprint_pads(target["ref"], target["pad"])
        if abs(_centre(p)[0] - centre[0]) <= HIT_NM
        and abs(_centre(p)[1] - centre[1]) <= HIT_NM
    ]
    if not pads:
        s.plan.unplaced.append(label + " (no such pad)")
        return
    net = pads[0].net
    if round(target["min_side"] * 1e6) < s.via_of(net)[0]:
        s.plan.unplaced.append(label + " (pad narrower than the via)")
        return
    at = _centre(pads[0])
    if any(_touches(pads[0], v, 0) for v in s.vias(net)):
        return
    if not s.in_pad_ok:
        s.plan.unplaced.append(label + NOT_DECLARED)
        return
    if s.via_blocker(at, net, in_pad=True) is None:
        s.add(net, label + EXPOSED, via=at)
    else:
        s.plan.unplaced.append(label + EXPOSED)


def _named(s: _Stitcher, target: dict, reach: int, have: int) -> None:
    """A via for a pad named on the command line, which DRC has no reason
    to name: beside every pad with that number (near_pad), or at the
    centre of each (in_pad, a plugged and capped build only)."""
    label = target["ref"] + ":" + target["pad"]
    pads = s.footprint_pads(target["ref"], target["pad"])
    if not pads:
        s.plan.unplaced.append(label + " (no such pad)")
        return
    if target["kind"] == "in_pad":
        for pad in pads:
            net = pad.net
            if any(_touches(pad, v, 0) for v in s.vias(net)):
                continue
            if s.via_blocker(_centre(pad), net, in_pad=True) is None:
                s.add(net, label + " (in pad)", via=_centre(pad))
            else:
                s.plan.unplaced.append(label + " (in pad)")
        return
    # Every pad with that number: a coaxial receptacle's two ground pads
    # share one, and each needs its own via.
    for pad in pads:
        net = pad.net
        centre, half, layer = _centre(pad), _half(pad), _pad_layer(pad)
        x0, y0, x1, y1 = pad.box
        if have > 0 and any(
            x0 - have <= v[0] <= x1 + have and y0 - have <= v[1] <= y1 + have
            for v in s.vias(net)
        ):
            continue
        start = half + s.via_of(net)[0] // 2 + STEP_NM
        for pos in around(centre, start, half + reach):
            if (
                s.via_blocker(pos, net) is None
                and s.track_fits(centre, pos, layer, net)
                and not s.makes_neck(net, (centre, pos, layer), pos)
            ):
                s.add(net, label, via=pos, track=(centre, pos, layer))
                break
        else:
            s.plan.unplaced.append(label)


def plan_islands(
    pcb: Path,
    nets: list[str],
    via: tuple[int, int] | None = None,
    floor_nm: int = 0,
) -> Plan:
    """A via for every island of the nets' pours on an outer layer, as the
    board's fill has them, that holds no via of its net: the first spot of
    a GRID_NM grid over the island, from its top left, where the via's
    ring lies inside the island and the via fits. Read the board with its
    pours freshly filled. `via` as for plan_stitch."""
    copper = Copper(pcb)
    s = _Stitcher(copper, via, None, floor_nm)
    board = copper.board
    for zone in board.root.all("zone"):
        if zone.first("keepout") is not None:
            continue
        net = board.net(zone)
        if net not in nets:
            continue
        r = s.via_of(net)[0] // 2
        lays = zone.first("layers") or zone.first("layer")
        names = lays.atoms() if lays is not None else []
        for layer in ("F.Cu", "B.Cu"):
            if not _on(names, layer, board.order):
                continue
            for (ring,) in board.fill(zone, layer, f"{pcb}: a zone"):
                if any(_inside(ring, v) for v in s.vias(net)):
                    continue
                xs, ys = [p[0] for p in ring], [p[1] for p in ring]
                y = min(ys) + r
                spot = None
                while y < max(ys) and spot is None:
                    x = min(xs) + r
                    while x < max(xs):
                        inside = all(
                            _inside(ring, (x + dx, y + dy))
                            for dx, dy in ((0, 0), (r, 0), (-r, 0), (0, r), (0, -r))
                        )
                        if inside and s.via_blocker((x, y), net) is None:
                            spot = (x, y)
                            break
                        x += GRID_NM
                    y += GRID_NM
                if spot is not None:
                    s.add(net, f"{net} island", via=spot)
    return s.plan


def _starts(c: Cluster, net: str) -> list[dict]:
    """Where a cluster can be stitched from, in the board's order: each
    pad, then each track's or arc's two ends and each via."""
    out = []
    for i in c.items:
        if i.kind == "pad" and i.source is not None:
            fp, pad = i.source
            out.append(
                {"kind": "pad", "ref": fp.ref, "pad": pad.number, "net": net,
                 "uuid": i.uuid}
            )  # fmt: skip
    seen: set[tuple[Point, str]] = set()
    for i in c.items:
        if i.kind == "via":
            ends, layer = [_at(i)], "F.Cu"  # PCB_VIA::GetLayer, its top
        elif i.kind in ("track", "arc"):
            ends, layer = _ends_of(i), next(iter(i.layers))
        else:
            continue
        for at in ends:
            if (at, layer) not in seen:
                seen.add((at, layer))
                out.append(
                    {"kind": "point", "x": at[0] / 1e6, "y": at[1] / 1e6,
                     "net": net, "layer": layer}
                )  # fmt: skip
    return out


def _area(ring: list[Point]) -> int:
    return (
        abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(ring, ring[1:] + ring[:1])))
        // 2
    )


def _ends_of(track: Item) -> list[Point]:
    """A track's or arc's start and end, as its file gives them."""
    assert track.node is not None
    return [p for h in ("start", "end") if (p := _xy(track.node, h)) is not None]


def _at(via: Item) -> Point:
    assert via.hole is not None
    return via.hole.a


def _ends(track: Item) -> tuple[Point, Point]:
    seg = track.shapes[0]
    assert isinstance(seg, Seg)
    return seg.a, seg.b


def _touches(item: Item, p: Point, accuracy: int) -> bool:
    """Whether p is on the item's copper or within accuracy of it, as
    pcbnew's HitTest answers: a track by its centre line and half its
    width, a via by its ring, a pad by its copper or its hole."""
    shapes = list(item.shapes)
    if item.kind == "pad" and item.hole is not None:
        shapes.append(item.hole)
    return any(collide_circle(Circle(p, 0), sh, accuracy) for sh in shapes)
