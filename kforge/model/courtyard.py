"""How far a footprint's courtyard stands from, or past, the board edge.

The courtyard is the footprint's own statement of where its body ends, so it
is the thing a cutter or a panel rail meets. Pads cannot say: a switch knob or
a connector's shell can stand well past its pads.

Edge.Cuts is flattened into short straight segments here (arcs at 0.002 mm
sagitta, always inside the true curve) so one segment-to-segment distance
serves every outline shape. Most parts are nowhere near an edge; those are
settled by one inside test, and only parts whose courtyard comes within the
caller's margin of an edge primitive get the detailed measurement.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise

from kforge.model import Design, EdgeArc, Part
from kforge.model.outline import seg_seg_gap
from kforge.model.vias import absolute_point

# Past the edge by less than this is flush, not an overhang: float noise.
_FLUSH_MM = 0.005
# Boundary samples for the inside test are at most this far apart.
_SAMPLE_MM = 0.05

Segment = tuple[float, float, float, float]


def _flatten_arc(a: EdgeArc) -> list[Segment]:
    if a.full:
        start, sweep = 0.0, 2 * math.pi
    elif a.counter_clockwise:
        start, sweep = a.start_rad, (a.end_rad - a.start_rad) % (2 * math.pi)
    else:
        start, sweep = a.start_rad, -((a.start_rad - a.end_rad) % (2 * math.pi))
    step = 2 * math.acos(max(0.0, 1 - 0.002 / a.r_mm)) if a.r_mm > 0 else 1.0
    n = max(2, math.ceil(abs(sweep) / max(step, 1e-3)))
    pts = [
        (
            a.cx_mm + a.r_mm * math.cos(start + sweep * i / n),
            a.cy_mm + a.r_mm * math.sin(start + sweep * i / n),
        )
        for i in range(n + 1)
    ]
    return [(*pts[i], *pts[i + 1]) for i in range(n)]


@dataclass(frozen=True)
class CourtyardClearance:
    """overhang_mm: how far the courtyard stands past the edge, 0.0 when it
    does not. gap_mm: the courtyard's distance to the nearest edge, or None
    when that is not under the margin the caller asked about."""

    overhang_mm: float
    gap_mm: float | None


class EdgeIndex:
    """Edge.Cuts of one board as flat segments, built once per run."""

    def __init__(self, design: Design):
        segs: list[Segment] = [
            (s.x1_mm, s.y1_mm, s.x2_mm, s.y2_mm) for s in design.edge_segments
        ]
        for a in design.edge_arcs:
            segs += _flatten_arc(a)
        self.segments = segs

    def _inside(self, x: float, y: float) -> bool:
        """Even-odd ray cast: a panel, a cutout and a slot all come out right."""
        inside = False
        for x1, y1, x2, y2 in self.segments:
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
        return inside

    def _distance(self, x: float, y: float, segs: list[Segment]) -> float:
        return min(
            (seg_seg_gap(x, y, x, y, *s) for s in segs),
            default=math.inf,
        )

    def courtyard_clearance(
        self, part: Part, within_mm: float
    ) -> CourtyardClearance | None:
        """None when the part draws no courtyard or the board has no edge."""
        lines = [
            [absolute_point(part, x, y) for x, y in line] for line in part.courtyard
        ]
        if not lines or not self.segments:
            return None
        xs = [p[0] for line in lines for p in line]
        ys = [p[1] for line in lines for p in line]
        x0, x1 = min(xs) - within_mm, max(xs) + within_mm
        y0, y1 = min(ys) - within_mm, max(ys) + within_mm
        near = [
            s
            for s in self.segments
            if max(s[0], s[2]) >= x0
            and min(s[0], s[2]) <= x1
            and max(s[1], s[3]) >= y0
            and min(s[1], s[3]) <= y1
        ]

        if not near:
            # No edge within reach: the whole courtyard is on one side of it.
            if self._inside(*lines[0][0]):
                return CourtyardClearance(0.0, None)
            depth = max(self._distance(x, y, self.segments) for x, y in zip(xs, ys))
            return CourtyardClearance(depth if depth >= _FLUSH_MM else 0.0, None)

        depth = 0.0
        for line in lines:
            for (ax, ay), (bx, by) in pairwise(line):
                n = max(1, math.ceil(math.hypot(bx - ax, by - ay) / _SAMPLE_MM))
                for i in range(n + 1):
                    px = ax + (bx - ax) * i / n
                    py = ay + (by - ay) * i / n
                    if not self._inside(px, py):
                        depth = max(depth, self._distance(px, py, self.segments))
        gap = min(
            seg_seg_gap(ax, ay, bx, by, *s)
            for line in lines
            for (ax, ay), (bx, by) in pairwise(line)
            for s in near
        )
        return CourtyardClearance(
            depth if depth >= _FLUSH_MM else 0.0,
            gap if gap <= within_mm else None,
        )
