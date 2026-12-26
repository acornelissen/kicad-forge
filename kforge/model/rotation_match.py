"""Find the rotation that best aligns one footprint's pad layout onto
another's, matched by pad number. Ported from IDEN45's
derive_cpl_rotations.py, which measured every RotationFact currently in
kforge/facts/rotations/*.toml this way: fetch a part's real EasyEDA
footprint, compare its pad positions against KiCad's, and find which of
0/90/180/270 degrees maps one onto the other with the smallest residual.

Pure geometry - no network, no kforge.model.Design dependency. Callers
supply pad lists already in each side's own local frame, Y-up, mm.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kforge.model import Part

_CANDIDATES = (0, 90, 180, 270)

# A poor fit at the best angle means the two footprints are not the same
# part. A margin this close between the best and second-best angle means
# the part is symmetric under both - can't be told apart.
#
# A fit is judged by the pads it lands on when their sizes are known: every
# EasyEDA pad centre must fall on its KiCad pad. A flat
# limit was meaningless on an 0201's 0.24 mm pads and refused an SMA diode
# whose EasyEDA land is 0.7 mm longer (C908233: 0.565 mm mean, every centre
# 45% of the way to its pad's edge). Across the 53 measured shipped facts
# the worst was 67%. MAX_RESIDUAL_MM is the limit only without pad sizes.
MAX_RESIDUAL_MM = 0.35
MIN_MARGIN_MM = 0.15
# A part whose pads are stored mirrored cannot be fitted by any rotation, and
# the failure looks like "wrong part". ICARUS proposed spotting it by the
# residual being FLAT across all four angles - they measured 4.98 / 4.97 /
# 4.99 / 4.97 on a 61-pad QFN that was correct to 4.9um once un-mirrored.
#
# Flatness is real but it does not discriminate: on 200 random pairs of
# unrelated pad sets, 159 were equally flat, because two point clouds of
# similar scale sit a similar mean distance apart at any rotation. So rather
# than infer a reflection from a symptom, test for it - un-mirror and refit.
# That answers the question outright and costs four more rotations.

Pad = tuple[str, float, float]  # (number, x_mm, y_mm)


@dataclass(frozen=True)
class RotationMatch:
    correction_deg: int | None
    residual_mm: float | None
    margin_mm: float | None
    n_pads: int
    note: str
    # How far the worst EasyEDA pad centre sits towards its KiCad pad's edge,
    # 0 at its centre, 1 at its edge; None when no pad sizes were given.
    worst_pad_fraction: float | None = None


def _rotate(x: float, y: float, deg: float) -> tuple[float, float]:
    t = math.radians(deg)
    return (x * math.cos(t) - y * math.sin(t), x * math.sin(t) + y * math.cos(t))


def _centre(points: list[tuple[float, float]]) -> tuple[float, float]:
    return (
        sum(p[0] for p in points) / len(points),
        sum(p[1] for p in points) / len(points),
    )


def _bucket(pads: tuple[Pad, ...]) -> dict[str, tuple[float, float]]:
    """Collapse repeated pad numbers (e.g. both halves of a switch pin) to
    their centroid."""
    d: dict[str, list[tuple[float, float]]] = {}
    for n, x, y in pads:
        d.setdefault(n, []).append((x, y))
    return {n: _centre(v) for n, v in d.items()}


def _score_angles(kv, ev, common) -> dict[int, float]:
    """Mean pad-to-pad distance at each candidate angle."""
    score = {}
    for c in _CANDIDATES:
        residuals = [
            math.hypot(*(p - q for p, q in zip(_rotate(*kv[n], c), ev[n])))
            for n in common
        ]
        score[c] = sum(residuals) / len(residuals)
    return score


def _worst_pad_fraction(kv, ev, common, angle, half) -> float:
    """At `angle`, the worst pad's offset from its KiCad pad's centre as a
    fraction of that pad's half size, along whichever axis is worse."""
    worst = 0.0
    for n in common:
        ex, ey = _rotate(*ev[n], -angle)
        hx, hy = half[n]
        for d, h in ((ex - kv[n][0], hx), (ey - kv[n][1], hy)):
            worst = max(worst, abs(d) / h if h > 0 else math.inf)
    return worst


def best_fit_rotation(
    kicad: tuple[Pad, ...],
    easyeda: tuple[Pad, ...],
    kicad_half: dict[str, tuple[float, float]] | None = None,
) -> RotationMatch:
    """The CPL placement correction to ADD to the board's own KiCad angle,
    matched by pad number and centred on the shared pads' own centroid so
    absolute placement never matters, only shape.

    `correction_deg` is directly comparable to `RotationFact.rotation` -
    every existing fact was produced by exactly this formula. It is NOT
    simply "the rotation that visually aligns kicad onto easyeda": step 4
    finds `d`, the rotation that maps KiCad's layout onto EasyEDA's. The
    board holds R(theta_k)*KiCad; JLCPCB places R(theta_c)*EasyEDA, which
    equals R(theta_c + d)*KiCad. For those to agree, theta_c = theta_k -
    d, so the correction to add to the KiCad angle is -d, not d.

    `kicad_half` gives each KiCad pad's half size (x, y) in the same frame,
    by pad number; with it, the fit is judged by whether every EasyEDA pad
    centre lands on its KiCad pad, not by MAX_RESIDUAL_MM.
    """
    common = sorted({n for n, _, _ in kicad} & {n for n, _, _ in easyeda})
    if not common:
        return RotationMatch(None, None, None, 0, "no pad numbers in common")

    K, E = _bucket(kicad), _bucket(easyeda)
    kc, ec = _centre([K[n] for n in common]), _centre([E[n] for n in common])
    kv = {n: (K[n][0] - kc[0], K[n][1] - kc[1]) for n in common}
    ev = {n: (E[n][0] - ec[0], E[n][1] - ec[1]) for n in common}

    if max(math.hypot(*v) for v in kv.values()) < 1e-6:
        return RotationMatch(None, None, None, len(common), "all pads coincident")

    score = _score_angles(kv, ev, common)
    order = sorted(_CANDIDATES, key=lambda c: score[c])
    best, second = order[0], order[1]
    residual = score[best]
    margin = score[second] - residual
    correction = (-best) % 360

    worst = (
        _worst_pad_fraction(kv, ev, common, best, kicad_half)
        if kicad_half is not None
        else None
    )
    fits = worst <= 1.0 if worst is not None else residual <= MAX_RESIDUAL_MM

    note = "ok"
    if not fits:
        # No angle fits, so there is no correction to report. Returning one
        # anyway made `kforge facts verify-rotation` print a confident number
        # for a part it could not fit, and the CLI's own INCONCLUSIVE path
        # unreachable. ICARUS put it exactly right: guessing 90 from a
        # mirrored fit is how a panel ships rotated.
        correction = None
        mirrored = {n: (x, -y) for n, (x, y) in kv.items()}
        mirror_scores = _score_angles(mirrored, ev, common)
        mirror_best = min(mirror_scores.values())
        if kicad_half is not None:
            mirror_angle = min(mirror_scores, key=lambda a: mirror_scores[a])
            mirror_fits = (
                _worst_pad_fraction(mirrored, ev, common, mirror_angle, kicad_half)
                <= 1.0
            )
        else:
            mirror_fits = mirror_best <= MAX_RESIDUAL_MM
        if mirror_fits:
            note = (
                f"MIRRORED FRAME, not a wrong part: no rotation fits (best "
                f"{residual:.3f}mm), but un-mirroring in Y fits to "
                f"{mirror_best:.3f}mm. These pads look like a footprint placed "
                "on the back, read without un-mirroring"
            )
        elif worst is not None:
            note = (
                f"NO GOOD FIT at any angle (best {residual:.3f}mm, an EasyEDA "
                f"pad centre {worst:.0%} of the way to the edge of its KiCad "
                "pad, so off its KiCad pad) - wrong part?"
            )
        else:
            note = f"NO GOOD FIT at any angle (best {residual:.3f}mm) - wrong part?"
    elif margin < MIN_MARGIN_MM:
        note = f"AMBIGUOUS: {best} and {second} within {margin:.3f}mm"
    return RotationMatch(correction, residual, margin, len(common), note, worst)


def marked_pad(
    pads: tuple[Pad, ...], dots: tuple[tuple[float, float], ...]
) -> str | None:
    """The pad a two-pad part's dots mark, or None when it has not exactly
    two pads, has no dot, a dot sits about as near one pad as the other,
    or its dots mark different pads. `pads` and `dots` share one frame."""
    centre = _bucket(pads)
    if len(centre) != 2:
        return None
    marked = set()
    for dx, dy in dots:
        (near, d1), (_, d2) = sorted(
            ((n, math.hypot(x - dx, y - dy)) for n, (x, y) in centre.items()),
            key=lambda t: t[1],
        )
        if d1 < 0.8 * d2:
            marked.add(near)
    return marked.pop() if len(marked) == 1 else None


def origin_offset(
    kicad: tuple[Pad, ...], easyeda: tuple[Pad, ...], correction_deg: int
) -> tuple[float, float]:
    """Where EasyEDA's footprint origin lands in KiCad's footprint frame
    (Y-up mm) once its pads sit on KiCad's, turned by correction_deg as the
    CPL turns it. JLCPCB places EasyEDA's origin at the CPL coordinate, so
    this is the point the CPL must name, not KiCad's origin.

    With both pad sets' shared-pad centroids kc and ec, KiCad's pads are
    R(correction)(E - ec) + kc, so EasyEDA's origin (E = 0) sits at
    kc - R(correction) ec."""
    common = sorted({n for n, _, _ in kicad} & {n for n, _, _ in easyeda})
    if not common:
        raise ValueError("no pad numbers in common")
    K, E = _bucket(kicad), _bucket(easyeda)
    kc = _centre([K[n] for n in common])
    ec = _centre([E[n] for n in common])
    rx, ry = _rotate(ec[0], ec[1], correction_deg)
    return (kc[0] - rx, kc[1] - ry)


# How far apart origin_offset and origin_by_extent may put EasyEDA's origin
# before neither is trusted. Both are exact on a symmetric land; the bias
# zh6 found on a SOT-23-3 was 0.03 mm.
ORIGIN_AGREE_MM = 0.01


def origin_by_extent(
    kicad: tuple[Pad, ...], easyeda: tuple[Pad, ...], correction_deg: int
) -> tuple[float, float]:
    """origin_offset with each footprint's shared pads located by the
    midpoint of their extent rather than their average.

    The average leans toward the side with more pads, and by more on the
    wider of two drawings: a SOT-23-3 drawn with rows at +-1.14 mm
    (EasyEDA's C140921) against +-1.05 mm (TI's DBZ0003A) puts the origin
    0.03 mm off, though both are centred on the body. The extent's midpoint
    does not lean, but has its own blind spot on lands that are not
    symmetric. Neither is right everywhere: when the two disagree, the
    origin is not known."""
    common = sorted({n for n, _, _ in kicad} & {n for n, _, _ in easyeda})
    if not common:
        raise ValueError("no pad numbers in common")
    K, E = _bucket(kicad), _bucket(easyeda)
    kc = _mid([K[n] for n in common])
    ec = _mid([E[n] for n in common])
    rx, ry = _rotate(ec[0], ec[1], correction_deg)
    return (kc[0] - rx, kc[1] - ry)


def _mid(points: list[tuple[float, float]]) -> tuple[float, float]:
    xs = [x for x, _ in points]
    ys = [y for _, y in points]
    return ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)


def board_pads_for_matching(part: Part) -> tuple[tuple[str, float, float], ...]:
    """A placed part's pads in the canonical Y-up frame the matcher and
    EasyEDA both use.

    Two corrections, not one. KiCad's file frame is Y-down, so a front-side
    part flips once. A part on B.Cu is stored mirrored in Y against the
    library's own footprint as well - KiCad's
    PinHeader_1x07_P1.27mm_Vertical_SMD_Pin1Left puts pad 1 at (-1.5, -3.81)
    and the ICARUS coupon's back-side J1 stores (-1.5, +3.81) - so that second
    reflection cancels the first.

    Getting this wrong is not a small error, and it does not look like one: no
    rotation undoes a reflection, so every candidate angle fits badly and the
    part reads as "not the same part". ICARUS saw a flat ~4.97mm residual at
    all four angles on a 61-pad QFN that was in fact correct to 4.9um.
    """
    if part.side == "B":
        return tuple((land.number, land.x_mm, land.y_mm) for land in part.lands)
    return tuple((land.number, land.x_mm, -land.y_mm) for land in part.lands)


def fact_pads(part: Part) -> tuple[tuple[str, float, float], ...]:
    """The pads a rotation fact records and is matched on: the part's pads as
    board_pads_for_matching gives them, less its paste-only apertures and its
    thermal vias. A paste-only aperture is a pad with no copper layer: a
    footprint that splits its stencil out (dyad.ink Rev B's U2 and U11) puts
    the part on the same copper as one that pastes each pad whole. A thermal via
    is a through-hole pad whose centre lies inside a larger pad with the same
    number. Boards add and drop them freely (IDEN45's T45 v6 has 12 fewer
    under the ESP32-S3's ground pad than KiCad's library), and the part
    lands on the same copper either way."""
    turn = part.rotation_deg or 0.0

    def inside(via, pad) -> bool:
        t = math.radians(pad.rotation_deg - turn)
        c, s = abs(math.cos(t)), abs(math.sin(t))
        hx = (c * pad.size_x_mm + s * pad.size_y_mm) / 2
        hy = (s * pad.size_x_mm + c * pad.size_y_mm) / 2
        return abs(via.x_mm - pad.x_mm) <= hx and abs(via.y_mm - pad.y_mm) <= hy

    def via(land) -> bool:
        return land.pad_type == "thru_hole" and any(
            pad is not land
            and pad.number == land.number
            and pad.size_x_mm * pad.size_y_mm > land.size_x_mm * land.size_y_mm
            and inside(land, pad)
            for pad in part.lands
        )

    def paste_only(land) -> bool:
        return (
            land.pad_type != "np_thru_hole"
            and bool(land.layers)
            and not any(layer.endswith(".Cu") for layer in land.layers)
        )

    keep = tuple(land for land in part.lands if not via(land) and not paste_only(land))
    return board_pads_for_matching(replace(part, lands=keep))
