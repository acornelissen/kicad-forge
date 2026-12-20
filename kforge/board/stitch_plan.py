"""What board stitch adds, decided from kforge's own reading of the board.

stitch joins a plane net's stranded copper to its plane. Which pads and
track ends are stranded is KiCad's to say (its DRC's unconnected items,
read by kforge.board.stitch); everything else is decided here:

  * For each stranded pad or track end, the pads and track ends joined to
    it on its layer are found (the island), and from each in turn, the
    named one first: a straight track to the nearest via or SMD pad of its
    net within reach that KiCad's DRC would pass, else a via on the
    nearest spot round it where DRC would pass the via and its track
    (kforge.board.clearance) and the via's ring keeps clear of every SMD
    pad. A board declared for via-in-pad may, as a last resort, take a via
    in one of the island's own pads.
  * A pad named on the command line gets a via of its own beside it, or
    at its centre (in_pad, a plugged and capped build only).
  * Once the pours are refilled, every outer-layer pour island of the
    nets that holds no via of its net gets one (plan_islands).

The result is kforge.board.edits primitives for a backend to carry out,
and what each group added was for, so KiCad's DRC can take a group out
again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from kforge import ForgeError
from kforge.board.clearance import Circle, Copper, Item, Seg, _inside, collide_circle
from kforge.board.copper import _on
from kforge.board.edits import AddTrack, AddVia, Edit
from kforge.board.fixvias_plan import (
    MASK_NM,
    STEP_NM,
    _centre,
    _half,
    _pad_layer,
    _reaches,
    _smd_near,
    around,
)
from kforge.model.from_pcb import _via_protection_declared

Point = tuple[int, int]

HIT_NM = 50_000  # how near a point must come to a track or pad to touch it
ISLAND_MAX = 64  # pads and track ends an island search collects at most
GRID_NM = 250_000  # the spots tried in a pour island, a grid this far apart


@dataclass
class Plan:
    edits: list[Edit] = field(default_factory=list)
    # Each group added: {"label", "via": [x, y] | None, "track": [ax, ay, bx,
    # by] | None}, in nm, as kforge.board._checked and _remove read them.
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
        own = in_pad and self.in_pad_ok
        width, drill = self.via_of(net)
        reach = max(width // 2, drill // 2 + MASK_NM)
        for p in _smd_near(self.copper, Circle(at, reach).box()):
            if _reaches(p, at, reach) and not (own and p.net == net):
                return p.name
        cand = self.copper.via_candidate(at, width, drill, net)
        return self.copper.via_blocker(cand, floor=self.floor)

    def track_fits(self, a: Point, b: Point, layer: str, net: str) -> bool:
        t = self.copper.candidate(a, b, self.width_of(net), layer, net)
        return self.copper.blocker(t, floor=self.floor) is None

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
        group: dict = {"label": label, "via": None, "track": None}
        if track is not None:
            a, b, layer = track
            w = self.width_of(net)
            t = self.copper.candidate(a, b, w, layer, net)
            item = self.copper.track_item(t)
            self.copper.replace(None, item)
            self.routed.insert(0, item)
            self.plan.edits.append(AddTrack(a, b, w, layer, net))
            group["track"] = [a[0], a[1], b[0], b[1]]
        if via is not None:
            width, drill = self.via_of(net)
            cand = self.copper.via_candidate(via, width, drill, net)
            item = self.copper.via_item(cand)
            self.copper.replace(None, item)
            self.routed.insert(0, item)
            self.plan.edits.append(AddVia(via, width, drill, net))
            group["via"] = [via[0], via[1]]
        self.plan.added.append(group)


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
    makes them: a stranded pad ("pad": ref, pad, net), a stranded track end
    or via ("point": x, y in mm, net), or a pad named to get a via beside
    it ("near_pad") or in it ("in_pad"). `via` is (ring width, drill)
    and `width` the track width, for every net; None takes each net's
    class's, as the router and DRC take it. floor_nm a floor on every copper clearance, on top of the board's
    rules."""
    s = _Stitcher(Copper(pcb), via, width, floor_nm)
    for target in targets:
        if target["kind"] in ("near_pad", "in_pad"):
            _named(s, target, search_nm, have_nm)
        else:
            _stranded(s, target, search_nm)
    return s.plan


def _stranded(s: _Stitcher, target: dict, reach: int) -> None:
    net = target["net"]
    if target["kind"] == "pad":
        label = target["ref"] + ":" + target["pad"]
        pads = s.footprint_pads(target["ref"], target["pad"])
        if not pads:
            s.plan.unplaced.append(label)
            return
        centre, half, layer = _centre(pads[0]), _half(pads[0]), _pad_layer(pads[0])
    else:
        x, y = target["x"], target["y"]
        label = f"{net}@{x:.2f},{y:.2f}"
        centre, half = (round(x * 1e6), round(y * 1e6)), 0
        # The layer of the first track or via of the net there: a via's is
        # the top layer, as PCB_VIA::GetLayer gives it.
        layer = "F.Cu"
        for t in s.routed:
            if t.net == net and _touches(t, centre, HIT_NM):
                layer = "F.Cu" if t.kind == "via" else next(iter(t.layers))
                break
    # DRC names one end of a stranded island; that end may be boxed in (a
    # pad row) while another end has room. Search from every pad and track
    # end of the island, the named one first.
    anchors = [(centre, half)] + [
        a for a in s.island(net, layer, centre) if a[0] != centre
    ]
    members = {a for a, _ in anchors}
    # Same-net copper already close by, a via or another SMD pad: a
    # straight track to it, when clear.
    near = s.vias(net) + [
        _centre(p) for p in s.pads
        if p.net == net and p.hole is None and layer in p.layers
        and _centre(p) not in members
    ]  # fmt: skip
    for a, _ in anchors:

        def dist(p: Point, a: Point = a) -> float:
            return ((p[0] - a[0]) ** 2 + (p[1] - a[1]) ** 2) ** 0.5

        for q in sorted((q for q in near if 0 < dist(q) <= reach), key=dist):
            if s.track_fits(a, q, layer, net):
                s.add(net, label, track=(a, q, layer))
                return
    for a, ahalf in anchors:
        start = ahalf + s.via_of(net)[0] // 2 + STEP_NM
        for pos in around(a, start, ahalf + reach):
            if s.via_blocker(pos, net) is None and s.track_fits(a, pos, layer, net):
                s.add(net, label, via=pos, track=(a, pos, layer))
                return
    if s.in_pad_ok:
        # Last resort: a via in one of the island's own pads, which a
        # plugged, capped build allows.
        for p in s.pads:
            if p.hole is not None or p.net != net or layer not in p.layers:
                continue
            q = _centre(p)
            if q in members and s.via_blocker(q, net, in_pad=True) is None:
                s.add(net, label + " (in pad)", via=q)
                return
    s.plan.unplaced.append(label)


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
            if s.via_blocker(pos, net) is None and s.track_fits(
                centre, pos, layer, net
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
