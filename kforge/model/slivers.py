"""Where KiCad's copper_sliver finding is: a port of the vertex test in
KiCad 10's pcbnew/drc/drc_test_provider_sliver_checker.cpp, whose position
kicad-cli's DRC report leaves out (the finding has no item to carry it).

KiCad merges all copper on a layer (zone fills, tracks, vias, pads,
graphics) into one polygon and walks each outer outline. A vertex is a
sliver when the copper there comes to a point sharper than 20 degrees
(DRCSliverAngleTolerance) and the two vertices either side of it are more
than 0.08 mm apart (DRCSliverWidthTolerance). Vertices closer than
0.0008 mm (DRCSliverMinimumLength) are stepped over, as KiCad does,
including the way it does so.

Pure geometry on integer coordinates (KiCad's nanometres, y down), so it
runs anywhere; kforge.board's layer_copper mode supplies the outlines.
"""

from __future__ import annotations

import math

Point = tuple[int, int]

_WIDTH_NM = 80_000  # ADVANCED_CFG m_SliverWidthTolerance, 0.08 mm
_MIN_LEN_NM = 800  # m_SliverMinimumLength, 0.0008 mm
_ANGLE_DEG = 20.0  # m_SliverAngleTolerance
_FLOAT_EPSILON = 1.1920928955078125e-07  # std::numeric_limits<float>::epsilon()


def find_slivers(outline: list[Point]) -> list[Point]:
    """The vertices of one outer outline KiCad reports as slivers, in the
    order it reports them."""
    pts = outline
    n = len(pts)
    if n <= 5:
        return []
    squared_width = _WIDTH_NM * _WIDTH_NM
    cos_tol = 2.0 * math.cos(math.radians(_ANGLE_DEG))

    def area(p: Point, q: Point, r: Point) -> int:
        return (q[1] - p[1]) * (r[0] - q[0]) - (q[0] - p[0]) * (r[1] - q[1])

    def locally_inside(a: int, b: int) -> bool:
        prev, nxt = (n + a - 1) % n, (a + 1) % n
        if area(pts[prev], pts[a], pts[nxt]) < 0:
            return (
                area(pts[a], pts[b], pts[nxt]) >= 0
                and area(pts[a], pts[prev], pts[b]) >= 0
            )
        return area(pts[a], pts[b], pts[prev]) < 0 or area(pts[a], pts[nxt], pts[b]) < 0

    found: list[Point] = []
    kk = 0
    while kk < n:
        prior_index = (n + kk - 1) % n
        next_index = (kk + 1) % n
        pt = pts[kk]
        prior = pts[prior_index]
        v_prior = (prior[0] - pt[0], prior[1] - pt[1])
        forward = 1
        offset = 1
        while (
            abs(v_prior[0]) < _MIN_LEN_NM
            and abs(v_prior[1]) < _MIN_LEN_NM
            and offset < n
        ):
            pt = pts[(kk + offset) % n]
            offset += 1
            v_prior = (prior[0] - pt[0], prior[1] - pt[1])
        if offset >= n:
            break
        after = pts[next_index]
        v_after = (after[0] - pt[0], after[1] - pt[1])
        while (
            abs(v_after[0]) < _MIN_LEN_NM
            and abs(v_after[1]) < _MIN_LEN_NM
            and forward < n
        ):
            next_index = (kk + forward) % n
            forward += 1
            after = pts[next_index]
            v_after = (after[0] - pt[0], after[1] - pt[1])
        if offset >= n:
            break
        kk_next = kk + offset
        if v_prior[0] * v_after[0] + v_prior[1] * v_after[1] > 0 and locally_inside(
            prior_index, next_index
        ):
            arm1 = float(v_prior[0] ** 2 + v_prior[1] ** 2)
            arm2 = float(v_after[0] ** 2 + v_after[1] ** 2)
            opp = float((after[0] - prior[0]) ** 2 + (after[1] - prior[1]) ** 2)
            cos_ang = abs((opp - arm1 - arm2) / (math.sqrt(arm1) * math.sqrt(arm2)))
            if (
                cos_ang > cos_tol
                and 2.0 - cos_ang > _FLOAT_EPSILON
                and opp > squared_width
            ):
                found.append(pt)
        kk = kk_next
    return found
