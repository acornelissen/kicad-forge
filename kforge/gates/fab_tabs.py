"""FAB-TABS: a snap-off tab is as wide as the fab house needs it.

A panel routed apart instead of V-cut holds its boards by tabs, each with
a row of small unplated holes (mouse bites) to snap along. JLCPCB wants
such a tab at least 5 mm wide. dyad.ink Rev B's rails were drawn on 3 mm
tabs, and so was ICARUS's coupon panel; nothing measured either, since DRC
has no idea what a tab is and FAB-PANEL looks at parts, not at the board
between two slots.

The tabs are read off the board as drawn. A row of small unplated holes
marks one: the gate walks across the row, outward both ways, measuring how
much board Edge.Cuts leaves along it, and the tab is where that is
narrowest with wider board on both sides. A row with no such neck (a
microphone's sound holes, a vent) is not a tab and is left alone. A tab
with no holes in it is not seen, nor is a rail drawn only while the
Gerbers are plotted: run the gate on the board that is plotted, with
`kforge gate --pcb`.

Only the width can fail. Hole size and spacing are printed beside what the
house recommends, because it only recommends them.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, replace

from kforge import ForgeError
from kforge.board.rules import ROUNDING_MM
from kforge.facts import load_fab_profile
from kforge.gates.base import UNCHECKED_KEY, Context, Finding, finish, na
from kforge.model import Design
from kforge.model.courtyard import EdgeIndex, Segment
from kforge.model.vias import absolute_pad_center

# A mouse bite is a small hole; a mounting hole starts above this.
BITE_MAX_MM = 1.0
# Holes this close, edge to edge, belong to one row.
ROW_GAP_MM = 1.0
# How far either side of the row to look for the slot and what is past it.
REACH_MM = 5.0
STEP_MM = 0.05
# The board has to widen by this much on both sides of a neck.
FLARE_MM = 1.0
# Two rows across one tab find the same neck.
SAME_TAB_MM = 0.5

Point = tuple[float, float]


@dataclass(frozen=True)
class _Hole:
    x: float
    y: float
    d: float


@dataclass(frozen=True)
class _Tab:
    x: float
    y: float
    width_mm: float


def _small_holes(design: Design) -> list[_Hole]:
    """Small unplated holes: NPTH pads, and circles drawn on Edge.Cuts."""
    holes = []
    for part in design.parts.values():
        for land in part.lands:
            if land.pad_type == "np_thru_hole" and 0 < land.drill_mm <= BITE_MAX_MM:
                holes.append(_Hole(*absolute_pad_center(part, land), land.drill_mm))
    holes += [
        _Hole(a.cx_mm, a.cy_mm, 2 * a.r_mm)
        for a in design.edge_arcs
        if a.full and 2 * a.r_mm <= BITE_MAX_MM
    ]
    return sorted(holes, key=lambda h: (h.x, h.y))


def _gap(a: _Hole, b: _Hole) -> float:
    return math.hypot(a.x - b.x, a.y - b.y) - (a.d + b.d) / 2


def _rows(holes: list[_Hole]) -> list[list[_Hole]]:
    """The holes in groups of two or more, each hole near another."""
    left, rows = list(holes), []
    while left:
        row = [left.pop(0)]
        for hole in row:  # grows as its neighbours are found
            near = [h for h in left if _gap(hole, h) <= ROW_GAP_MM]
            row += near
            left = [h for h in left if h not in near]
        if len(row) > 1:
            rows.append(row)
    return rows


def _along(row: list[_Hole], cx: float, cy: float) -> Point:
    """The direction the row runs in, as a unit vector."""
    xx = sum((h.x - cx) ** 2 for h in row)
    yy = sum((h.y - cy) ** 2 for h in row)
    xy = sum((h.x - cx) * (h.y - cy) for h in row)
    angle = math.atan2(2 * xy, xx - yy) / 2
    return math.cos(angle), math.sin(angle)


def _span(segments: list[Segment], t: float) -> Point | None:
    """The stretch of board that holds s = 0 on the line at t, in the row's
    own frame (s along it, t across), or None when that point is off it."""
    cuts = sorted(
        s1 + (t - t1) * (s2 - s1) / (t2 - t1)
        for s1, t1, s2, t2 in segments
        if (t1 > t) != (t2 > t)
    )
    below = [s for s in cuts if s <= 0]
    if len(below) % 2 == 0 or len(below) == len(cuts):
        return None
    return below[-1], cuts[len(below)]


def _walk(segments: list[Segment], way: int) -> Iterator[tuple[float, Point]]:
    """The board's span on each line from the row outward, one way, until
    the board ends."""
    for i in range(round(REACH_MM / STEP_MM) + 1):
        t = way * i * STEP_MM
        span = _span(segments, t)
        if span is None:
            return
        yield t, span


def _neck(segments: list[Segment]) -> tuple[float, Point] | None:
    """The narrowest line across the tab the row is on, with wider board on
    both sides of it, or None when the row is on no such neck."""
    sides = []
    for way in (1, -1):
        side: list[tuple[float, Point]] = []
        least = math.inf
        for t, (a, b) in _walk(segments, way):
            side.append((t, (a, b)))
            least = min(least, b - a)
            if b - a >= least + FLARE_MM:
                break  # past the tab, on the board or the rail
        sides.append(side)

    def width(line: tuple[float, Point]) -> float:
        return line[1][1] - line[1][0]

    necks = []
    for side, other in (sides, sides[::-1]):
        if not side:
            return None
        at = min(range(len(side)), key=lambda i: width(side[i]))
        wide = width(side[at]) + FLARE_MM
        if any(width(line) >= wide for line in side[at:]) and any(
            width(line) >= wide for line in side[:at] + other
        ):
            necks.append(side[at])
    if not necks:
        return None
    # Straight sides are as narrow all the way across: name the middle, so
    # that every row on the tab finds the same place.
    lines = sides[1][::-1] + sides[0]
    first = last = lines.index(min(necks, key=width))
    level = width(lines[first]) + ROUNDING_MM
    while first > 0 and width(lines[first - 1]) <= level:
        first -= 1
    while last < len(lines) - 1 and width(lines[last + 1]) <= level:
        last += 1
    return (lines[first][0] + lines[last][0]) / 2, lines[(first + last) // 2][1]


def _measure(row: list[_Hole], edges: list[Segment]) -> _Tab | str | None:
    """The tab a row of holes is on, None when it is on none, or why that
    cannot be told."""
    cx = sum(h.x for h in row) / len(row)
    cy = sum(h.y for h in row) / len(row)
    ux, uy = _along(row, cx, cy)
    found: list[_Tab] = []
    # Two rows close together can be longer across the tab than along it,
    # so both directions are tried; along the bridge there is no neck.
    for ax, ay in ((ux, uy), (-uy, ux)):
        framed = [
            (
                (x1 - cx) * ax + (y1 - cy) * ay,
                (y1 - cy) * ax - (x1 - cx) * ay,
                (x2 - cx) * ax + (y2 - cy) * ay,
                (y2 - cy) * ax - (x2 - cx) * ay,
            )
            for x1, y1, x2, y2 in edges
        ]
        near = [
            s
            for s in framed
            if min(abs(s[1]), abs(s[3])) <= REACH_MM or s[1] * s[3] < 0
        ]
        if _span(near, 0.0) is None:
            return "they lie off the board as Edge.Cuts draws it, or it is not closed there"
        neck = _neck(near)
        if neck is not None:
            t, (a, b) = neck
            s = (a + b) / 2
            found.append(_Tab(cx + s * ax - t * ay, cy + s * ay + t * ax, b - a))
    return min(found, key=lambda tab: tab.width_mm, default=None)


def _range(values: list[float]) -> str:
    low, high = f"{min(values):.2f}", f"{max(values):.2f}"
    return f"{low} mm" if low == high else f"{low} to {high} mm"


class FabTabs:
    id = "FAB-TABS"
    what = "each snap-off tab with mouse bites is as wide as the fab house asks"
    stages = frozenset({"layout", "fab"})
    origin = (
        "dyad.ink Rev B's rails and ICARUS's coupon panel were both held by "
        "3 mm tabs where JLCPCB asks for 5 mm; a review caught the first and "
        "nothing caught the second (2026-12-29)"
    )

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")
        design = ctx.load_pcb()
        rows = _rows(_small_holes(design))
        if not rows:
            return na(
                self, "no row of small unplated holes: no snap-off tab to measure"
            )

        # The bites themselves, where Edge.Cuts draws them, are not the
        # tab's sides.
        sides = replace(
            design,
            edge_arcs=tuple(
                a
                for a in design.edge_arcs
                if not (a.full and 2 * a.r_mm <= BITE_MAX_MM)
            ),
        )
        edges = EdgeIndex(sides).segments
        tabs: list[_Tab] = []
        bitten: list[list[_Hole]] = []
        findings: list[Finding] = []
        for row in rows:
            tab = _measure(row, edges)
            if isinstance(tab, str):
                at = (row[0].x, row[0].y)
                findings.append(
                    Finding(
                        key=f"{UNCHECKED_KEY}:holes@{at[0]:.1f},{at[1]:.1f}",
                        detail=(
                            f"{len(row)} small unplated holes from ({at[0]:.2f}, "
                            f"{at[1]:.2f}) look like a tab's mouse bites, but {tab}. "
                            "The tab was not measured"
                        ),
                        at=(at,),
                    )
                )
            elif tab is not None:
                bitten.append(row)
                if all(
                    math.hypot(tab.x - t.x, tab.y - t.y) > SAME_TAB_MM for t in tabs
                ):
                    tabs.append(tab)
        if not tabs and not findings:
            return na(
                self,
                f"{len(rows)} row(s) of small unplated holes, none on a neck of "
                "board: no snap-off tab to measure",
            )
        if not tabs:
            return finish(self, ctx, findings, "no tab could be measured")

        narrowest = min(t.width_mm for t in tabs)
        measured = f"{len(tabs)} snap-off tab(s), the narrowest {narrowest:.2f} mm"
        house = ctx.board_config().get("fab")
        try:
            profile = load_fab_profile(house) if house else None
        except ForgeError:
            profile = None  # FAB-DFM reports the unknown house
        bites = profile.mouse_bites if profile else None
        if bites is None:
            why = (
                f"{profile.name}'s profile has no least width for a tab with mouse bites"
                if profile
                else "kforge.toml names no fab house kforge knows"
            )
            if findings:
                return finish(self, ctx, findings, f"{measured}; not judged: {why}")
            return na(self, f"{measured}; not judged: {why}")
        assert profile is not None

        for tab in sorted(tabs, key=lambda t: (t.x, t.y)):
            if tab.width_mm < bites.min_tab_width_mm - ROUNDING_MM:
                findings.append(
                    Finding(
                        key=f"tab@{tab.x + 0.0:.1f},{tab.y + 0.0:.1f}",
                        detail=(
                            f"the tab at ({tab.x:.2f}, {tab.y:.2f}) is "
                            f"{tab.width_mm:.2f} mm wide at its narrowest, under "
                            f"{profile.name}'s {bites.min_tab_width_mm:g} mm for a tab "
                            "with mouse bites; widen it"
                        ),
                        at=((tab.x, tab.y),),
                    )
                )
        gaps = [
            min(_gap(h, o) for o in row if o is not h) for row in bitten for h in row
        ]
        across = _range([h.d for row in bitten for h in row])
        return finish(
            self,
            ctx,
            findings,
            f"{measured} against {profile.name}'s {bites.min_tab_width_mm:g} mm; "
            f"holes {across} across and {_range(gaps)} apart, not judged",
            notes=[f"holes: {bites.advice}", f"tab width: {bites.source}"],
        )
