"""What board join draws, decided from kforge's own reading of the board.

Pad n of one part is joined to pad n of another, or to pad N+1-n with
mirror, by three tracks on one layer: out of each pad along its own part's
axis nearest the way to the other part for `lead`, then straight across.
A single-layer flex is exactly this: its strip cannot reorder conductors,
so each pair is its own run.

The result is a list of kforge.board.edits primitives for a backend to
carry out. join checks no clearance, as it never has: the strip between
the two parts is drawn for these tracks alone.
"""

from __future__ import annotations

import math
from pathlib import Path

from kforge import ForgeError
from kforge.board.clearance import Rules
from kforge.board.copper import _Board, _moved, _rot
from kforge.board.edits import AddTrack
from kforge.board.layout import _Footprint

Point = tuple[int, int]


def plan_join(
    pcb: Path,
    src: str,
    dst: str,
    *,
    mirror: bool = False,
    lead: int = 1_000_000,
    width: int | None = None,
    layer: str = "F.Cu",
    pads: list[str] | None = None,
) -> list[AddTrack]:
    """The tracks that join src's numbered pads to dst's. `width` None takes
    each pair's net class track width. Raises ForgeError when the parts'
    numbered pads differ, src has no pad asked for, a pair's pads are on
    two nets, or the parts sit on one spot."""
    board = _Board(pcb)
    rules = Rules(pcb)
    if width is not None and width < rules.min_track:
        raise ForgeError(
            f"join: --width {width / 1e6:g} mm is below the board's minimum"
            f" track width, {rules.min_track / 1e6:g} mm"
        )
    on = board.layer(layer)
    fa, fb = _part(board, src), _part(board, dst)
    a, b = _numbered(fa), _numbered(fb)
    if sorted(a) != sorted(b):
        raise ForgeError(f"{src} and {dst} have different numbered pads")
    wanted = sorted(a)
    if pads:
        missing = [n for n in pads if not n.isdigit() or int(n) not in a]
        if missing:
            raise ForgeError(f"{src} has no pad {missing[0]}")
        wanted = [int(n) for n in pads]
    pairs = []
    for n in wanted:
        m = max(a) + 1 - n if mirror else n
        (pa, na), (pb, nb) = a[n], b[m]
        if na != nb:
            raise ForgeError(f"{src}:{n} is on {na} but {dst}:{m} is on {nb}")
        pairs.append((pa, pb, na))
    dx, dy = fb.pos[0] - fa.pos[0], fb.pos[1] - fa.pos[1]
    d = math.hypot(dx, dy)
    if d == 0:
        raise ForgeError(
            f"{src} and {dst} are on the same spot, so there is no way from one"
            " to the other. Place them first"
        )
    ux, uy = dx / d, dy / d
    # Each lead leaves along its own part's axis nearest the way to the
    # other part, so it runs straight out of the pad; only the middle run
    # crosses any offset. Aimed at the other part's origin, a lead sloped
    # with any offset between the two (dyad.ink Rev B's hinge flex, a
    # 1.5 mm jog, 2026-12-14).
    ax, ay = _nearest_axis(fa.rot, ux, uy)
    bx, by = _nearest_axis(fb.rot, -ux, -uy)
    edits = []
    for ca, cb, net in pairs:
        w = width if width is not None else _class_width(rules, net)
        la = (round(ca[0] + ax * lead), round(ca[1] + ay * lead))
        lb = (round(cb[0] + bx * lead), round(cb[1] + by * lead))
        for start, end in ((ca, la), (la, lb), (lb, cb)):
            edits.append(AddTrack(start, end, w, on, net))
    return edits


def _part(board: _Board, ref: str) -> _Footprint:
    fp = next((f for f in board.footprints if f.ref == ref), None)
    if fp is None:
        raise ForgeError(f"no part {ref} on the board")
    return fp


def _numbered(fp: _Footprint) -> dict[int, tuple[Point, str]]:
    """Each numbered pad's place on the board (as pcbnew's GetPosition
    gives it) and net, by number; of pads sharing a number, the last."""
    return {
        int(p.number): (_moved(fp.pos, _rot(p.pos, fp.rot)), p.net)
        for p in fp.pads
        if p.number.isdigit()
    }


def _nearest_axis(rot: float, ux: float, uy: float) -> tuple[float, float]:
    """The unit vector along one of a part's own four axis directions that
    points most nearly along (ux, uy). KiCad's y runs down, so a part
    turned by +rot has its x axis at -rot (FOOTPRINT::GetOrientation)."""
    a = math.radians(rot)
    c, s = math.cos(a), -math.sin(a)
    axes = [(c, s), (-s, c), (-c, -s), (s, -c)]
    best = max(axes, key=lambda v: v[0] * ux + v[1] * uy)
    return (round(best[0], 12), round(best[1], 12))


def _class_width(rules: Rules, net: str) -> int:
    width = rules.track_width(net)
    if width <= 0:
        raise ForgeError(
            f"join: {net}'s net class gives a track width of 0 mm; give"
            " --width, or set the class's track width"
        )
    return width
