"""Which of a part's pads are its exposed pads."""

from __future__ import annotations

from kforge.model import Land, Part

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
    edge, and is not."""
    smd = [l for l in part.lands if l.pad_type == "smd"]
    marked = [l for l in smd if l.heatsink]
    if marked or len(smd) < 5:
        return marked
    areas = sorted(l.size_x_mm * l.size_y_mm for l in smd)
    median = areas[len(areas) // 2]
    big = max(smd, key=lambda l: l.size_x_mm * l.size_y_mm)
    if big.size_x_mm * big.size_y_mm < EXPOSED_RATIO * median:
        return []
    xs, ys = [l.x_mm for l in smd], [l.y_mm for l in smd]
    span = max(max(xs) - min(xs), max(ys) - min(ys))
    off = max(
        abs(big.x_mm - (min(xs) + max(xs)) / 2), abs(big.y_mm - (min(ys) + max(ys)) / 2)
    )
    return [big] if off <= 0.15 * span else []
