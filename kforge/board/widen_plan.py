"""What board widen changes, decided from kforge's own reading of the board.

Each straight track on the nets goes to the target width, or the widest step
below it that KiCad's DRC would pass (kforge.board.clearance) and that makes
no neck in its own net's copper (kforge.board.connection_width), and never
less than it had. The last stretch into a pad narrower than the target is
split off first and kept no wider than the pad: a wide track on one end of
a two-pad part heats that end faster in reflow and can tombstone it.

The result is a list of kforge.board.edits primitives for a backend to carry
out, and a record of each track widened for the DRC passes that follow.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from kforge.board.clearance import (
    Copper,
    Item,
    Seg,
    _boxes_meet,
    _inside,
    _point_sq,
    collide,
)
from kforge.board.connection_width import Local
from kforge.board.edits import AddTrack, Edit, SetTrack

Point = tuple[int, int]

# The stretch into a pad: the pad's half-length and this much more.
NECK_NM = 250_000
# A track no longer than its neck and this much more is not split.
NECK_SLACK_NM = 50_000


@dataclass
class _Track:
    """A straight track as widen changes it."""

    a: Point
    b: Point
    width: int
    layer: str
    net: str
    uuid: str = ""  # "" for a stub this widen adds
    item: Item | None = field(default=None, repr=False)
    moved: bool = False

    @property
    def key(self) -> str:
        """The track by where it lies, which a later pass finds again
        after the board is saved."""
        return f"{self.a[0]},{self.a[1]},{self.b[0]},{self.b[1]},{self.layer}"


def plan_widen(
    pcb: Path,
    nets: list[str],
    width_nm: int,
    step_nm: int,
    floor_nm: int = 0,
    caps: dict[str, dict] | None = None,
) -> tuple[list[Edit], list[dict]]:
    """The edits that widen the nets' tracks, and a record of each track
    widened: its label, key, ends, width and original width.

    caps (key -> {max, orig} in nm) narrows each track DRC refused on an
    earlier pass back towards its original width; when caps are given, only
    those tracks are touched and no pad necks are split."""
    copper = Copper(pcb)
    local = Local(copper)
    wanted = set(nets)
    pads = [
        i for i in copper.items if i.kind == "pad" and i.connected and i.net in wanted
    ]
    tracks = [
        _Track(s.a, s.b, s.width, next(iter(i.layers)), i.net, i.uuid, i)
        for i in copper.items
        if i.kind == "track" and i.net in wanted
        for s in i.shapes
        if isinstance(s, Seg)
    ]
    stubs: list[_Track] = []
    if not caps:
        for t in tracks:
            stubs += _neck(copper, t, pads, width_nm)
    changed = []
    # pcbnew's board.Add put each stub first among the tracks, so the old
    # step met them first, the last made first; then the board's own, in
    # file order. The order decides which of two tracks gets a gap both want.
    for t in [*reversed(stubs), *tracks]:
        key = t.key
        if caps and key not in caps:
            continue
        orig = caps[key]["orig"] if caps and key in caps else t.width
        top = min(width_nm, caps[key]["max"]) if caps and key in caps else width_nm
        for _, p in _entered(copper, t, pads):
            top = min(top, min(_pad_of(p)[1].size))
        w = top
        while w > orig:
            cand = copper.candidate(t.a, t.b, w, t.layer, t.net, t.uuid or None)
            skip = (t.item,) if t.item is not None else ()
            if copper.blocker(cand, floor=floor_nm, skip=skip) is None and not (
                local.made(t.net, t.layer, [{"track": (t.a, t.b, w)}], drop=skip)
            ):
                break
            w -= step_nm
        w = max(w, orig)
        if w == t.width:
            continue
        _set(copper, t, t.a, t.b, w)
        changed.append(
            {
                "label": f"{t.net} track at {t.a[0] / 1e6:.2f},{t.a[1] / 1e6:.2f}",
                "via": None,
                "track": [t.a[0], t.a[1], t.b[0], t.b[1]],
                "key": key,
                "width": w,
                "orig": orig,
                "layer": t.layer,
                "half": w // 2,
            }
        )
    edits: list[Edit] = [AddTrack(s.a, s.b, s.width, s.layer, s.net) for s in stubs]
    edits += [SetTrack(t.uuid, t.a, t.b, t.width) for t in tracks if t.moved]
    return edits, changed


def finding_caps(
    widened: list[dict],
    findings: list[list[tuple[float, float]]],
    step_nm: int,
    reach_nm: int,
) -> dict[str, dict]:
    """The widened tracks to step back one step for DRC's new spacing
    findings: each within reach_nm of any item a finding names (positions
    in mm), every one of them, so the same findings give the same caps
    whatever order they name their items in. Caps as plan_widen takes
    them."""
    spots = [(round(x * 1e6), round(y * 1e6)) for f in findings for x, y in f]
    caps = {}
    for g in widened:
        ax, ay, bx, by = g["track"]
        if any(_point_sq((ax, ay), (bx, by), p) <= reach_nm * reach_nm for p in spots):
            caps[g["key"]] = {"max": g["width"] - step_nm, "orig": g["orig"]}
    return caps


def neck_caps(
    widened: list[dict],
    necks: list,
    step_nm: int,
    reach_nm: int,
) -> dict[str, dict]:
    """The widened tracks to step back one step for the new necks kforge
    found after the refill (kforge.board.connection_width): each that comes
    near enough to one to have made it (connection_width.near, within
    reach_nm of its copper). Caps as plan_widen takes them."""
    from kforge.board.connection_width import near

    return {
        g["key"]: {"max": g["width"] - step_nm, "orig": g["orig"]}
        for g in widened
        if any(near(g, n, reach_nm) for n in necks)
    }


def pour_caps(
    pcb: Path,
    widened: list[dict],
    step_nm: int,
    lost: list[Point],
    radius_nm: int | None,
) -> dict[str, dict]:
    """The widened tracks to step back when the refill lost a pour
    connection: each within radius_nm of a pad or track the refill cut off
    (lost; any widened track when radius_nm is None) that now leaves a channel of another net's pour narrower than
    the pour can fill, where its old width did not. A pour
    keeps its clearance from the copper on both sides of a channel and
    fills nothing narrower than its min_thickness, so a widened track can
    cut it in two (MRBP's VBUS, which pinched GND off a pad). Each is
    capped at the widest step that leaves the channel open, or its old
    width; caps as plan_widen takes them."""
    copper = Copper(pcb)
    tracks = {
        f"{s.a[0]},{s.a[1]},{s.b[0]},{s.b[1]},{next(iter(i.layers))}": i
        for i in copper.items
        if i.kind == "track"
        for s in i.shapes
        if isinstance(s, Seg)
    }
    caps = {}
    for g in widened:
        item = tracks.get(g["key"])
        if item is None:
            continue
        seg = item.shapes[0]
        assert isinstance(seg, Seg)
        if radius_nm is not None and not any(
            _point_sq(seg.a, seg.b, p) <= radius_nm * radius_nm for p in lost
        ):
            continue
        old = Seg(seg.a, seg.b, g["orig"])
        w = seg.width
        while w > g["orig"] and _pinches(copper, item, Seg(seg.a, seg.b, w), old):
            w -= step_nm
        w = max(w, g["orig"])
        if w < seg.width:
            caps[g["key"]] = {"max": w, "orig": g["orig"]}
            layer = next(iter(item.layers))
            narrower = copper.track_item(
                copper.candidate(seg.a, seg.b, w, layer, item.net, item.uuid), item.uuid
            )
            copper.replace(item, narrower)
            tracks[g["key"]] = narrower
    return caps


def _pinches(copper: Copper, track: Item, seg: Seg, old: Seg) -> bool:
    """Whether the track at seg leaves a pour of another net a channel
    narrower than it fills, beside other copper or the board edge, where
    at old it did not."""
    layer = next(iter(track.layers))
    rules = copper.rules
    slack = 2 * copper.board.max_error  # the fill's own outline is that far off
    most = 2 * copper.reach + max((t for _, t in copper.fills), default=0) + slack
    x0, y0, x1, y1 = box = seg.box()
    around = (x0 - most, y0 - most, x1 + most, y1 + most)
    for zone, thick in copper.fills:
        if layer not in zone.layers or zone.net == track.net:
            continue
        if not _boxes_meet(box, zone.box, copper.reach):
            continue
        mine = rules.clearance(zone, track, layer).hi
        near = [
            (o.shapes, rules.clearance(zone, o, layer).hi)
            for o in copper.near(around, layer)
            if o is not track and not (o.connected and o.net == zone.net)
        ]
        near += [(e.shapes, rules.edge(e, zone).hi) for e in copper.edges]
        for shapes, theirs in near:
            need = mine + theirs + thick + slack
            now = any(collide(seg, sh, need) for sh in shapes)
            if now and not any(collide(old, sh, need) for sh in shapes):
                return True
    return False


def _set(copper: Copper, t: _Track, a: Point, b: Point, width: int) -> None:
    """Change the track, on the board kforge holds as on the one it writes."""
    t.a, t.b, t.width, t.moved = a, b, width, True
    item = copper.track_item(copper.candidate(a, b, width, t.layer, t.net), t.uuid)
    copper.replace(t.item, item)
    t.item = item


def _pad_of(pad: Item) -> tuple:
    """The footprint and pad a pad item was read from."""
    if pad.source is None:
        raise ValueError(f"{pad.name} was not read from a footprint")
    return pad.source


def _hit(copper: Copper, pad: Item, p: Point) -> bool:
    """PAD::HitTest( point ): inside the pad's copper as KiCad draws it
    inside its outline (ERROR_INSIDE), or on its hole."""
    fp, pad_ = _pad_of(pad)
    for poly in copper.board.pad_polys(fp, pad_, copper.board.max_error, False):
        if _inside(poly[0], p) and not any(_inside(h, p) for h in poly[1:]):
            return True
    if pad.hole is None:
        return False
    h = pad.hole
    reach = (h.width + 1) // 2
    sq = _point_sq(h.a, h.b, p)
    return sq == 0 or sq < reach * reach


def _entered(copper: Copper, t: _Track, pads: list[Item]) -> list[tuple[bool, Item]]:
    """The pads of t's net on t's layer that hold one of its ends, each with
    whether it is the start."""
    found = []
    for at_start, end in ((True, t.a), (False, t.b)):
        for p in pads:
            if p.net == t.net and t.layer in p.layers and _hit(copper, p, end):
                found.append((at_start, p))
    return found


def _neck(copper: Copper, t: _Track, pads: list[Item], target: int) -> list[_Track]:
    """Split off the last stretch of t into each pad it enters that is
    narrower than target, as a stub of its own at t's width."""
    stubs = []
    for at_start, p in _entered(copper, t, pads):
        size = _pad_of(p)[1].size
        if min(size) >= target:
            continue
        neck = max(size) // 2 + NECK_NM
        length = math.hypot(t.b[0] - t.a[0], t.b[1] - t.a[1])
        if length <= neck + NECK_SLACK_NM:
            continue
        pad_end, far = (t.a, t.b) if at_start else (t.b, t.a)
        f = neck / length
        cut = (
            int(pad_end[0] + (far[0] - pad_end[0]) * f),
            int(pad_end[1] + (far[1] - pad_end[1]) * f),
        )
        stub = _Track(pad_end, cut, t.width, t.layer, t.net)
        stub.item = copper.track_item(
            copper.candidate(pad_end, cut, t.width, t.layer, t.net)
        )
        copper.replace(None, stub.item)
        stubs.append(stub)
        if at_start:
            _set(copper, t, cut, t.b, t.width)
        else:
            _set(copper, t, t.a, cut, t.width)
    return stubs
