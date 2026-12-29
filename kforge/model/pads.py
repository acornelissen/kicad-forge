"""Which of a part's pads are its exposed pads."""

from __future__ import annotations

from kforge.model import Land, Part
from kforge.model.vias import has_copper

# An unmarked pad this many times its part's median pad, and central, is
# taken as the exposed pad (see exposed_pads).
EXPOSED_RATIO = 4.0


def exposed_pads(part: Part) -> list[Land]:
    """A part's exposed pads: those its footprint marks as heatsink pads,
    or, where it marks none, the one large pad at the centre of its pads.

    Footprints from KiCad's libraries carry the mark. Imported and
    hand-made ones mostly do not: the radio whose ground pad started this
    check had none. So a pad at least EXPOSED_RATIO times the area of the
    part's median pad, lying at the centre of a part with five pads or
    more, is taken as one. A connector's mounting pad is large and at the
    edge, and is not.

    A module may draw its exposed pad as a grid of small pads that share
    one number: ESP32-S3-WROOM-1U's is nine pads numbered 41 (Espressif
    datasheet v1.8, p46). Such a cluster is judged as one pad, the box
    around it, so a via in a gap between its pads is in it."""
    smd = [l for l in part.lands if l.pad_type == "smd"]
    marked = [l for l in smd if l.heatsink]
    if marked or len(smd) < 5:
        return marked
    areas = sorted(l.size_x_mm * l.size_y_mm for l in smd)
    median = areas[len(areas) // 2]
    candidates = [max(smd, key=_area), *_clusters(part, smd)]
    big = max(candidates, key=_area)
    if _area(big) < EXPOSED_RATIO * median:
        return []
    xs, ys = [l.x_mm for l in smd], [l.y_mm for l in smd]
    span = max(max(xs) - min(xs), max(ys) - min(ys))
    off = max(
        abs(big.x_mm - (min(xs) + max(xs)) / 2), abs(big.y_mm - (min(ys) + max(ys)) / 2)
    )
    return [big] if off <= 0.15 * span else []


# A cluster's pads cover at least this share of the box around them, and
# each stands no further from the nearest other than its own shorter side:
# a grid of sub-pads does, a connector's two mounting pads do not.
_CLUSTER_FILL = 0.4


def _area(land: Land) -> float:
    return land.size_x_mm * land.size_y_mm


def _clusters(part: Part, smd: list[Land]) -> list[Land]:
    """Each set of two or more copper pads that share a number and a net and
    lie packed together, as one pad the size of the box around them, in the
    footprint's own frame. A footprint's paste windows share a number, often
    none, and are not pads."""
    by_number: dict[tuple[str, str | None], list[Land]] = {}
    for land in smd:
        if land.net and land.number and has_copper(land):
            by_number.setdefault((land.number, land.net), []).append(land)
    turn = part.rotation_deg or 0.0
    out = []
    for (number, net), lands in by_number.items():
        if len(lands) < 2:
            continue
        half = [_half_sizes(land, turn) for land in lands]
        x0 = min(l.x_mm - hx for l, (hx, _) in zip(lands, half, strict=True))
        x1 = max(l.x_mm + hx for l, (hx, _) in zip(lands, half, strict=True))
        y0 = min(l.y_mm - hy for l, (_, hy) in zip(lands, half, strict=True))
        y1 = max(l.y_mm + hy for l, (_, hy) in zip(lands, half, strict=True))
        box = (x1 - x0) * (y1 - y0)
        if box <= 0 or sum(map(_area, lands)) < _CLUSTER_FILL * box:
            continue
        if not _packed(lands, half):
            continue
        out.append(
            Land(
                number, (x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, "rect",
                pad_type="smd", net=net, layers=lands[0].layers, rotation_deg=turn,
            )
        )  # fmt: skip
    return out


def _packed(lands: list[Land], half: list[tuple[float, float]]) -> bool:
    """Whether every pad has another of the set within its own shorter
    side, edge to edge."""
    for i, (a, (ax, ay)) in enumerate(zip(lands, half, strict=True)):
        gaps = (
            max(abs(a.x_mm - b.x_mm) - ax - bx, abs(a.y_mm - b.y_mm) - ay - by, 0.0)
            for j, (b, (bx, by)) in enumerate(zip(lands, half, strict=True))
            if j != i
        )
        if min(gaps) > 2 * min(ax, ay):
            return False
    return True


def _half_sizes(land: Land, turn: float) -> tuple[float, float]:
    """A pad's half width and height along its footprint's axes: a pad
    turned a quarter within its footprint lies the other way."""
    own = (land.rotation_deg - turn) % 180
    w, h = land.size_x_mm / 2, land.size_y_mm / 2
    return (h, w) if abs(own - 90) < 1 else (w, h)
