"""What board fanout adds, decided from kforge's own reading of the board.

fanout is the step a person does before routing a tight part. From each
SMD pad of the parts asked for (on a net, and on one of the nets asked
for, if any), in order from the middle of each row outwards:

  * A stub along the pad's escape direction, ending in a via unless asked
    for none: straight out first, then 22.5 and 45 degrees away from the
    middle of the row, each length_nm past the pad and then 0.1 mm longer
    at a time, up to 1.5 mm more: a dogbone, so the outer pads of a
    fine-pitch field escape on diagonals and their vias stagger. The first
    where KiCad's DRC would pass the stub and the via
    (kforge.board.clearance), the via's ring keeps clear of every SMD
    pad, and neither makes a neck in the net's copper
    (kforge.board.connection_width), is taken.
  * With to_pour, a link to its own net's pour (a kforge:pour zone)
    instead: a lead length_nm straight out, then straight on to the
    nearest point inside the pour within reach that fits, with a via there
    when the pour is on another layer.

A pad a locked straight track already starts from was fanned out by an
earlier run and is left alone. Everything is locked, so the router keeps
it and unroute leaves it.

The result is kforge.board.edits primitives for a backend to carry out,
and what each group added was for, so the check after the refill can take
a group out again (kforge.board._checked).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

import pyclipper

from kforge import ForgeError
from kforge.board.clearance import (
    POUR_PREFIX,
    Area,
    Copper,
    Item,
    Seg,
    _inside,
    _uuid,
)
from kforge.board.connection_width import Local
from kforge.board.copper import _moved, _rot
from kforge.board.edits import AddTrack, AddVia, Edit
from kforge.board.fixvias_plan import _centre, _pad_layer

Point = tuple[int, int]

STEP_NM = 100_000  # each try at a pad reaches this much further
LONGER_NM = 1_500_000  # and goes on to this much past the stub's length
POUR_GRID_NM = 100_000  # the spots tried inside a pour, a grid this far apart
POUR_MARGIN_NM = 50_000  # and this far inside it, past the track or via
POUR_TRIES = 3000  # the nearest spots tried


@dataclass
class Plan:
    edits: list[Edit] = field(default_factory=list)
    # Each group added: {"label", "net", "via": [x, y] | None, "radius",
    # "track": [ax, ay, bx, by] | None, "layer", "half" its width}, in nm, as
    # kforge.board._checked and _remove read them.
    added: list[dict] = field(default_factory=list)
    unplaced: list[str] = field(default_factory=list)


class _Fanout:
    """The board as fanout sees it while it adds: kforge's copper, with
    each stub and via added as it goes."""

    def __init__(
        self,
        copper: Copper,
        width: int | None,
        via: tuple[int | None, int | None],
        floor: int,
    ) -> None:
        self.copper = copper
        if width is not None and width < copper.rules.min_track:
            raise ForgeError(
                f"fanout: --width {width / 1e6:g} mm is below the board's minimum"
                f" track width, {copper.rules.min_track / 1e6:g} mm"
            )
        # A given size holds for every net; None takes each net's class's.
        self.width = width
        self.via = via
        self.floor = floor
        # Where a locked straight track starts: a pad fanned out already.
        self.starts = {
            i.shapes[0].a
            for i in copper.items
            if i.kind == "track" and isinstance(i.shapes[0], Seg) and _locked(i)
        }
        self.local = Local(copper)
        self.plan = Plan()

    def width_of(self, net: str) -> int:
        if self.width:
            return self.width
        width = self.copper.rules.track_width(net)
        if width <= 0:
            raise ForgeError(
                f"fanout: {net}'s net class gives a track width of 0 mm; give"
                " --width, or set the class's track width"
            )
        return width

    def via_of(self, net: str) -> tuple[int, int]:
        """The (ring width, drill) of a via of net: each the size given,
        else the net's class's."""
        width, drill = self.copper.rules.via_size(net)
        width = self.via[0] or width
        drill = self.via[1] or drill
        if width <= 0 or drill <= 0:
            raise ForgeError(
                f"fanout: {net}'s net class gives a via of 0 mm; set the class's"
                " via in the board setup"
            )
        return width, drill

    def track_blocker(self, a: Point, b: Point, layer: str, net: str) -> str | None:
        t = self.copper.candidate(a, b, self.width_of(net), layer, net)
        return self.copper.blocker(t, floor=self.floor)

    def makes_neck(
        self, net: str, tracks: list[tuple[Point, Point, str]], via: Point | None
    ) -> bool:
        """Whether the tracks, and the via at their end, would make a neck in
        net's copper (kforge.board.connection_width): a stub that grazes a
        pad of its own net beside it does."""
        w = self.width_of(net)
        ring = None if via is None else {"via": (via, self.via_of(net)[0])}
        layers = list(self.copper.board.order) if via is not None else []
        layers += [lay for _, _, lay in tracks if lay not in layers]
        for layer in layers:
            add: list[dict] = [
                {"track": (a, b, w)} for a, b, lay in tracks if lay == layer
            ]
            if ring is not None:
                add.append(ring)
            if add and self.local.made(net, layer, add):
                return True
        return False

    def via_blocker(self, at: Point, net: str) -> str | None:
        """What stops a via of net at `at`, or None. Its ring and hole also
        keep off every SMD pad, its own pad's included: a via in a pad's
        mask opening wicks paste, and a ring lapping into one leaves the
        hole under a sliver of mask (PCB-VIAPAD)."""
        width, drill = self.via_of(net)
        pad = self.copper.smd_pad_at_via(at, width, drill)
        if pad is not None:
            return pad.name
        cand = self.copper.via_candidate(at, width, drill, net)
        return self.copper.via_blocker(cand, floor=self.floor)

    def add(
        self,
        net: str,
        label: str,
        via: Point | None = None,
        track: tuple[Point, Point, str] | None = None,
    ) -> None:
        """Add a locked track, a locked via, or both, as one group."""
        group: dict = {"label": label, "via": None, "track": None, "net": net}
        if track is not None:
            a, b, layer = track
            w = self.width_of(net)
            t = self.copper.candidate(a, b, w, layer, net)
            self.copper.replace(None, self.copper.track_item(t))
            self.starts.add(a)
            self.plan.edits.append(AddTrack(a, b, w, layer, net, locked=True))
            group.update(track=[a[0], a[1], b[0], b[1]], layer=layer, half=w // 2)
        if via is not None:
            width, drill = self.via_of(net)
            cand = self.copper.via_candidate(via, width, drill, net)
            self.copper.replace(None, self.copper.via_item(cand))
            self.plan.edits.append(AddVia(via, width, drill, net, locked=True))
            group.update(via=[via[0], via[1]], radius=width // 2)
        self.plan.added.append(group)


def plan_fanout(
    pcb: Path,
    refs: list[str],
    nets: list[str],
    *,
    width: int | None = None,
    via_size: tuple[int | None, int | None] = (None, None),
    length: int = 400_000,
    via: bool = True,
    to_pour: bool = False,
    reach_mm: float = 3.0,
    floor_nm: int = 0,
) -> Plan:
    """What fans out the pads of `refs` (only those on `nets`, if any).
    `width` is the stub's width and `via_size` the via's (ring width,
    drill), for every net; None takes each net's class's. floor_nm a floor
    on every copper clearance, on top of the board's rules."""
    copper = Copper(pcb)
    f = _Fanout(copper, width, via_size, floor_nm)
    pads = {}
    for item in copper.items:
        if item.kind == "pad" and item.source is not None:
            pads[id(item.source[1])] = item
    for ref in refs:
        fp = next((x for x in copper.board.footprints if x.ref == ref), None)
        if fp is None:
            f.plan.unplaced.append(ref)
            continue
        where = {id(p): _moved(fp.pos, _rot(p.pos, fp.rot)) for p in fp.pads}
        spots = [where[id(p)] for p in fp.pads]
        for p in sorted(fp.pads, key=lambda p: _lateral(fp, spots, where[id(p)])):
            pad = pads[id(p)]
            net = pad.net
            if not net or net.startswith("unconnected-") or pad.hole is not None:
                continue
            if not pad.layers:
                continue  # paste or mask alone: no copper to fan out
            if nets and net not in nets:
                continue
            centre = _centre(pad)
            if centre in f.starts:
                continue  # fanned out already, by an earlier run
            ux, uy = _outward(fp, spots, centre)
            x0, y0, x1, y1 = pad.box
            half = int(abs(ux) * (x1 - x0) / 2 + abs(uy) * (y1 - y0) / 2)
            layer = _pad_layer(pad)
            label = ref + ":" + p.number
            if to_pour:
                _to_pour(f, pad, net, layer, half, (ux, uy), length, reach_mm, label)
            else:
                _dogbone(f, fp, centre, net, layer, half, (ux, uy), length, via, label)
    return f.plan


def _dogbone(
    f: _Fanout, fp, centre: Point, net: str, layer: str, half: int,
    u: tuple[float, float], length: int, via: bool, label: str,
) -> None:  # fmt: skip
    ux, uy = u
    seen: dict[str, int] = {}
    # Angles away from the middle of the row first.
    side = (centre[0] - fp.pos[0]) * uy - (centre[1] - fp.pos[1]) * ux
    away = 1 if side >= 0 else -1
    step = length
    while step <= length + LONGER_NM:
        for deg in (0, -22.5 * away, 22.5 * away, -45 * away, 45 * away):
            a = math.radians(deg)
            dx = ux * math.cos(a) - uy * math.sin(a)
            dy = ux * math.sin(a) + uy * math.cos(a)
            end = (
                int(centre[0] + dx * (half + step)),
                int(centre[1] + dy * (half + step)),
            )
            what = f.track_blocker(centre, end, layer, net)
            if what is None and via:
                what = f.via_blocker(end, net)
            if what is None and f.makes_neck(
                net, [(centre, end, layer)], end if via else None
            ):
                what = "a neck in its net's copper"
            if what is not None:
                seen[what] = seen.get(what, 0) + 1
                continue
            f.add(net, label, via=end if via else None, track=(centre, end, layer))
            return
        step += STEP_NM
    f.plan.unplaced.append(label + _blocked_by(seen))


def _to_pour(
    f: _Fanout, pad: Item, net: str, layer: str, half: int,
    u: tuple[float, float], lead: int, reach_mm: float, label: str,
) -> None:  # fmt: skip
    """Join the pad to its own net's pour: a straight lead out of the pad,
    then straight on to the nearest point inside the pour that fits,
    ending in a via when the pour is on another layer."""
    # The board's zones named for the net, as sync --pours names them.
    named = {
        _uuid(z) for z in f.copper.board.root.all("zone")
        if (n := z.first("name")) is not None and n.atoms() == [POUR_PREFIX + net]
    }  # fmt: skip
    pours = [z for z in f.copper.pours if z.footprint is None and z.uuid in named]
    if not pours:
        f.plan.unplaced.append(f"{label} (no pour of its net)")
        return
    centre = _centre(pad)
    esc = (int(centre[0] + u[0] * (half + lead)), int(centre[1] + u[1] * (half + lead)))
    reach = round(reach_mm * 1e6)
    cands = []
    for z in pours:
        same = layer in z.layers
        margin = (
            f.width_of(net) // 2 if same else f.via_of(net)[0] // 2
        ) + POUR_MARGIN_NM
        area = z.shapes[0]
        assert isinstance(area, Area)
        inner = _inset(area, margin)
        if not inner:
            continue
        xs = [p[0] for outline, _ in inner for p in outline]
        ys = [p[1] for outline, _ in inner for p in outline]
        x0, x1 = max(min(xs), centre[0] - reach), min(max(xs), centre[0] + reach)
        y0, y1 = max(min(ys), centre[1] - reach), min(max(ys), centre[1] + reach)
        for x in range(x0, x1 + 1, POUR_GRID_NM):
            for y in range(y0, y1 + 1, POUR_GRID_NM):
                d = math.hypot(x - centre[0], y - centre[1])
                if d <= reach and _contains(inner, (x, y)):
                    cands.append((d, (x, y), same))
    if not cands:
        f.plan.unplaced.append(f"{label} (its pour is more than {reach_mm} mm away)")
        return
    cands.sort(key=lambda c: c[0])
    for _, p, same in cands[:POUR_TRIES]:
        for path in ((centre, p), (centre, esc, p)):
            segs = list(zip(path, path[1:]))  # noqa: RUF007 - the pairs, in order
            if (
                all(f.track_blocker(a, b, layer, net) is None for a, b in segs)
                and (same or f.via_blocker(p, net) is None)
                and not f.makes_neck(
                    net, [(a, b, layer) for a, b in segs], None if same else p
                )
            ):
                for i, (a, b) in enumerate(segs):
                    last = i == len(segs) - 1
                    f.add(
                        net, label,
                        via=p if last and not same else None, track=(a, b, layer),
                    )  # fmt: skip
                return
    f.plan.unplaced.append(f"{label} (no clear way to its pour within {reach_mm} mm)")


def _inset(area: Area, by: int) -> list[tuple[list[Point], list[list[Point]]]]:
    """The zone's outline shrunk by `by` with every corner chamfered, as
    pcbnew's SHAPE_POLY_SET::Inflate(-by, CHAMFER_ALL_CORNERS) makes it, on
    Clipper's square join (kforge.board.router.inset): each outline left,
    with its holes."""
    paths = []
    for poly in area.polys:
        for i, ring in enumerate(poly):
            ring = list(ring)
            if len(ring) < 3:
                continue
            # Clipper wants the outline one way round and each hole the other.
            if pyclipper.Orientation(ring) != (i == 0):
                ring = ring[::-1]
            paths.append(ring)
    if not paths:
        return []
    offset = pyclipper.PyclipperOffset()
    offset.AddPaths(paths, pyclipper.JT_SQUARE, pyclipper.ET_CLOSEDPOLYGON)
    tree = offset.Execute2(-by)
    out: list[tuple[list[Point], list[list[Point]]]] = []

    def walk(node) -> None:
        for child in node.Childs:
            if child.IsHole:
                continue
            holes = [[(int(x), int(y)) for x, y in h.Contour] for h in child.Childs]
            out.append(([(int(x), int(y)) for x, y in child.Contour], holes))
            for h in child.Childs:
                walk(h)

    walk(tree)
    return out


def _contains(inner, p: Point) -> bool:
    """SHAPE_POLY_SET::Contains: inside an outline and in none of its holes."""
    return any(
        _inside(outline, p) and not any(_inside(h, p) for h in holes)
        for outline, holes in inner
    )


def _outward(fp, spots: list[Point], at: Point) -> tuple[float, float]:
    """The direction the pad at `at` escapes: along the axis it sits
    furthest out on, relative to the extent of the footprint's pads
    (`spots`); a tie goes along the shorter span (across a two-row BGA,
    not along it)."""
    ox, oy = fp.pos
    angle = math.radians(fp.rot)
    c, s = math.cos(angle), math.sin(angle)

    def local(p: Point) -> tuple[float, float]:
        dx, dy = p[0] - ox, p[1] - oy
        return dx * c - dy * s, dx * s + dy * c

    pts = [local(p) for p in spots]
    xs, ys = [x for x, _ in pts], [y for _, y in pts]
    cx, cy = (max(xs) + min(xs)) / 2.0, (max(ys) + min(ys)) / 2.0
    sx = max(1.0, (max(xs) - min(xs)) / 2.0)
    sy = max(1.0, (max(ys) - min(ys)) / 2.0)
    lx, ly = local(at)
    nx, ny = (lx - cx) / sx, (ly - cy) / sy
    use_y = sy <= sx if abs(abs(nx) - abs(ny)) < 1e-6 else abs(ny) > abs(nx)
    if use_y:
        dx, dy = 0.0, (1.0 if ny >= 0 else -1.0)
    else:
        dx, dy = (1.0 if nx >= 0 else -1.0), 0.0
    # back to board coordinates
    return dx * c + dy * s, -dx * s + dy * c


def _lateral(fp, spots: list[Point], at: Point) -> float:
    """How far the pad at `at` sits from the middle of its row, across its
    escape direction. Middle pads fan out first, straight; outer ones then
    take the diagonals away from the middle: a dogbone."""
    ux, uy = _outward(fp, spots, at)
    rx, ry = at[0] - fp.pos[0], at[1] - fp.pos[1]
    return abs(rx * uy - ry * ux)


def _blocked_by(seen: dict[str, int]) -> str:
    """The things that stopped a pad's every try, most often first, as the
    rest of a sentence: " (blocked by R1:2, via of GND)"."""
    if not seen:
        return ""
    order = sorted(seen, key=lambda w: (-seen[w], w))
    return " (blocked by " + ", ".join(order[:3]) + ")"


def _locked(item: Item) -> bool:
    node = item.node
    if node is None:
        return False
    lock = node.first("locked")
    # (locked yes) in KiCad 10; a bare `locked` atom in older files.
    return (lock is not None and lock.atoms() == ["yes"]) or "locked" in node.atoms()
