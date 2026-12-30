"""Find the rotation that best aligns one footprint's pad layout onto
another's, matched by pad number (pair_pads first pairs a polarised
part's pads by role where both symbols name it). Ported from IDEN45's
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
    from kforge.model import Land, Part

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


def shared_numbers(kicad: tuple[Pad, ...], easyeda: tuple[Pad, ...]) -> list[str]:
    """The pad numbers both sides use. An empty number is not one: it says
    a footprint left the pad unnumbered, not which pad it is."""
    return sorted(({n for n, _, _ in kicad} & {n for n, _, _ in easyeda}) - {""})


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
    common = shared_numbers(kicad, easyeda)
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


# The pin names that say which end of a polarised part is which. "+" and
# "-" count: EasyEDA's LED symbols name the anode "+" (C440448), and a
# battery's or buzzer's positive pin is the one an anode's place takes.
_ROLES = {
    "a": "anode",
    "anode": "anode",
    "+": "anode",
    "k": "cathode",
    "cathode": "cathode",
    "-": "cathode",
}


def polarity_role(name: str) -> str | None:
    """The polarity role, "anode" or "cathode", a pin name says, or None."""
    return _ROLES.get(name.strip().lower())


def _roles(names: dict[str, str]) -> dict[str, str]:
    """Each pad number's polarity role, by its pin name. EasyEDA names many
    diodes' pins A and C (C908233, C82046): a "C" counts as the cathode on
    a symbol that also names an anode, and on no other, where it may be a
    collector."""
    roles = {n: r for n, name in names.items() if (r := polarity_role(name))}
    if "anode" in roles.values():
        for n, name in names.items():
            if name.strip().lower() == "c":
                roles[n] = "cathode"
    return roles


@dataclass(frozen=True)
class Pairing:
    """How EasyEDA's pads are paired with KiCad's. `renames` gives, for
    each EasyEDA pad number paired by role, the KiCad pad number it pairs
    with; every other pad pairs with the KiCad pad of its own number.
    `refusal` says why no pairing can be trusted, when none can."""

    renames: dict[str, str]
    by_role: bool
    refusal: str | None = None


def pair_pads(
    kicad_names: dict[str, str],
    easyeda_names: dict[str, str],
    easyeda_numbers: frozenset[str] = frozenset(),
) -> Pairing:
    """Pair pads by polarity role where both symbols name it.

    On a part with two pads, any pairing with equal spacing fits once the
    pads are centred, so pairing by number reads a reversed LED as a perfect
    fit: C440448's EasyEDA pad 1 is its anode, KiCad's LED_PLCC_2835's pad 1
    its cathode, and the 180 measured by number put one on the other.

    The names map a pad number to its symbol's pin name; easyeda_numbers
    are EasyEDA's pad numbers, named or not. Where both
    sides name each role on exactly one pad, those pads pair by role. Where
    both name roles but not one pad each, pads pair by number unless some
    number is the anode on one side and the cathode on the other, which
    refuses. Where either side names none, pads pair by number."""
    k_roles, e_roles = _roles(kicad_names), _roles(easyeda_names)
    if not k_roles or not e_roles:
        return Pairing({}, False)

    def by_role(roles: dict[str, str]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for n, r in sorted(roles.items()):
            out.setdefault(r, []).append(n)
        return out

    k_by, e_by = by_role(k_roles), by_role(e_roles)
    if set(k_by) == set(e_by) and all(
        len(k_by[r]) == 1 and len(e_by[r]) == 1 for r in k_by
    ):
        renames = {e_by[r][0]: k_by[r][0] for r in k_by}
        # A pad left to pair by number must not take a number a role pad
        # was given: both would land on one KiCad pad.
        for n in (easyeda_names.keys() | easyeda_numbers) - renames.keys():
            if n in renames.values():
                return Pairing(
                    {},
                    True,
                    f"EasyEDA's pad {n} is not paired by role, but KiCad's pad "
                    f"{n} is its {k_roles[n]}: cannot pair the pads",
                )
        return Pairing(renames, True)
    crossed = sorted(n for n in k_roles.keys() & e_roles.keys()
                     if k_roles[n] != e_roles[n])  # fmt: skip
    if crossed or not k_roles.keys() & e_roles.keys():
        why = (
            f"pad {crossed[0]} is the {k_roles[crossed[0]]} on KiCad's symbol "
            f"and the {e_roles[crossed[0]]} on EasyEDA's"
            if crossed
            else "no pad is named the same role on both symbols"
        )
        return Pairing(
            {},
            False,
            f"POLARITY: both symbols name anode and cathode pins, but not one "
            f"pad each, and {why}: cannot pair the pads",
        )
    return Pairing({}, False)


def renamed(pads: tuple[Pad, ...], renames: dict[str, str]) -> tuple[Pad, ...]:
    """`pads` with each number in `renames` replaced by the one it maps to."""
    return tuple((renames.get(n, n), x, y) for n, x, y in pads)


# How far apart two pads' areas must be to count as clearly different: a
# library draws a land a little larger or smaller than another, but not a
# quarter larger on one pad and a quarter smaller on its neighbour. By
# number, C440448's pad 1 is 1.76 times its pad 2 on LED_PLCC_2835 and 0.68
# times on EasyEDA's footprint.
SIZE_RATIO = 1.25
# How elongated a pad must be, on both footprints, for its long side to
# count. Libraries draw a SOD-123 pad either way: 0.90 x 1.20 mm on KiCad's
# D_SOD-123 and 1.20 x 0.95 mm on EasyEDA's for C82046, which fits both.
ASPECT_RATIO = 2.0


def land_size_conflict(
    kicad: dict[str, tuple[float, float]],
    easyeda: dict[str, tuple[float, float]],
    correction_deg: int,
) -> str | None:
    """Why the paired pads' lands clearly disagree at `correction_deg`, or
    None when they do not.

    Each argument maps a pad number (EasyEDA's already paired to KiCad's)
    to its pad's (width, height) in mm on its footprint's axes. EasyEDA's
    are turned by the correction first. Two things count, and only where
    both are clear: a pad long across one axis on one side and across the
    other on the other, and two pads whose sizes are the other way round
    on the two sides (KiCad's pad 1 the larger, EasyEDA's the smaller).
    A footprint drawn a little larger all over passes."""
    turned = correction_deg % 180 == 90
    e = {n: ((h, w) if turned else (w, h)) for n, (w, h) in easyeda.items()}
    common = sorted(n for n in kicad.keys() & e.keys()
                    if min(kicad[n]) > 0 and min(e[n]) > 0)  # fmt: skip

    def clear(a: float, b: float, ratio: float = SIZE_RATIO) -> int:
        """1 if a is clearly larger than b, -1 if clearly smaller, else 0."""
        if a >= ratio * b:
            return 1
        if b >= ratio * a:
            return -1
        return 0

    for n in common:
        (kw, kh), (ew, eh) = kicad[n], e[n]
        if clear(kw, kh, ASPECT_RATIO) * clear(ew, eh, ASPECT_RATIO) < 0:
            return (
                f"pad {n} is {kw:.2f} x {kh:.2f} mm on KiCad's footprint and "
                f"{ew:.2f} x {eh:.2f} mm on EasyEDA's at {correction_deg}: "
                "long across the other axis"
            )
    area = {n: (kicad[n][0] * kicad[n][1], e[n][0] * e[n][1]) for n in common}
    for i, a in enumerate(common):
        for b in common[i + 1 :]:
            if clear(area[a][0], area[b][0]) * clear(area[a][1], area[b][1]) < 0:
                big, small = (a, b) if area[a][0] > area[b][0] else (b, a)
                return (
                    f"KiCad's pad {big} is larger than its pad {small} "
                    f"({area[big][0]:.2f} against {area[small][0]:.2f} mm2), "
                    f"but the EasyEDA pad paired with {big} is the smaller "
                    f"({area[big][1]:.2f} against {area[small][1]:.2f} mm2)"
                )
    return None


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
    common = shared_numbers(kicad, easyeda)
    if not common:
        raise ValueError("no pad numbers in common")
    K, E = _bucket(kicad), _bucket(easyeda)
    kc = _centre([K[n] for n in common])
    ec = _centre([E[n] for n in common])
    rx, ry = _rotate(ec[0], ec[1], correction_deg)
    return (kc[0] - rx, kc[1] - ry)


@dataclass(frozen=True)
class Box:
    """A KiCad pad's place, and the box round its copper, which a custom
    pad does not centre on its place. Footprint frame, Y-up mm."""

    pad: Pad
    lo: tuple[float, float]
    hi: tuple[float, float]

    @property
    def number(self) -> str:
        return self.pad[0]


@dataclass(frozen=True)
class Unpaired:
    """The pads that took no part in a fit by number and land on nothing.
    Both are given in KiCad's footprint frame, Y-up mm: EasyEDA's as they
    sit at the fitted angle, under EasyEDA's own numbers."""

    kicad: tuple[Pad, ...]
    easyeda: tuple[Pad, ...]


def _on(pad: Pad, box: Box) -> bool:
    return box.lo[0] <= pad[1] <= box.hi[0] and box.lo[1] <= pad[2] <= box.hi[1]


def _placed(
    kicad: tuple[Box, ...],
    easyeda: tuple[Pad, ...],
    correction_deg: int,
    what: tuple[Pad, ...] | None = None,
) -> tuple[Pad, ...]:
    """EasyEDA's pads, or `what` else it draws, in KiCad's footprint frame
    once `correction_deg` has put its pads on KiCad's."""
    ox, oy = origin_offset(tuple(k.pad for k in kicad), easyeda, correction_deg)
    points = easyeda if what is None else what
    turned = ((n, *_rotate(x, y, correction_deg)) for n, x, y in points)
    return tuple((n, x + ox, y + oy) for n, x, y in turned)


def unpaired_pads(
    kicad: tuple[Box, ...], easyeda: tuple[Pad, ...], correction_deg: int
) -> Unpaired:
    """The pads the fit by number did not use, less those that meet a pad
    the other side did not use either once the fit has placed them.

    Numbers alone can fit a part the wrong way round: a side switch's two
    terminals fit at 0 and at 180 alike, and only its mounting tabs, which
    one footprint left unnumbered, say which (C139802, ICARUS Rev B)."""
    common = set(shared_numbers(tuple(k.pad for k in kicad), easyeda))
    ours = [k for k in kicad if k.number not in common]
    placed = _placed(kicad, easyeda, correction_deg)
    theirs = [e for e in placed if e[0] not in common]
    return Unpaired(
        kicad=tuple(k.pad for k in ours if not any(_on(e, k) for e in theirs)),
        easyeda=tuple(e for e in theirs if not any(_on(e, k) for k in ours)),
    )


def missed_holes(
    kicad: tuple[Box, ...],
    easyeda: tuple[Pad, ...],
    correction_deg: int,
    drilled: tuple[Box, ...],
    holes: tuple[Pad, ...],
) -> tuple[Pad, ...]:
    """EasyEDA's unplated `holes` that meet none of KiCad's `drilled` holes
    at `correction_deg`, in KiCad's footprint frame: a peg or a post with
    board under it. KiCad's footprint may drill more (C49234237, a Cherry
    MX, has plate-mount pegs EasyEDA leaves out), and one that drills none
    says nothing."""
    if not drilled:
        return ()
    placed = _placed(kicad, easyeda, correction_deg, holes)
    return tuple(h for h in placed if not any(_on(h, d) for d in drilled))


def turned_fit(
    kicad: tuple[Box, ...],
    easyeda: tuple[Pad, ...],
    correction_deg: int,
    drilled: tuple[Box, ...] = (),
    holes: tuple[Pad, ...] = (),
) -> tuple[int, tuple[tuple[str, str], ...]] | None:
    """The one other angle at which every pad lands on a pad and every hole
    on a hole, whatever the numbers say, and the (EasyEDA, KiCad) numbers that then change places;
    None when no other angle or more than one does."""
    fits = []
    for angle in _CANDIDATES:
        if angle == correction_deg:
            continue
        placed = _placed(kicad, easyeda, angle)
        landed = {e: next((k for k in kicad if _on(e, k)), None) for e in placed}
        if None in landed.values():
            continue
        if not all(any(_on(e, k) for e in placed) for k in kicad):
            continue
        if missed_holes(kicad, easyeda, angle, drilled, holes):
            continue
        common = set(shared_numbers(tuple(k.pad for k in kicad), easyeda))
        swaps = sorted({(e[0], k.number) for e, k in landed.items()
                        if k and e[0] in common and e[0] != k.number})  # fmt: skip
        fits.append((angle, tuple(swaps)))
    return fits[0] if len(fits) == 1 else None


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
    common = shared_numbers(kicad, easyeda)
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


def _paste_only(land: Land) -> bool:
    return (
        land.pad_type != "np_thru_hole"
        and bool(land.layers)
        and not any(layer.endswith(".Cu") for layer in land.layers)
    )


def _half_size(land: Land, turn: float) -> tuple[float, float]:
    """A pad's half extent on its footprint's own axes."""
    t = math.radians(land.rotation_deg - turn)
    c, s = abs(math.cos(t)), abs(math.sin(t))
    return (
        (c * land.size_x_mm + s * land.size_y_mm) / 2,
        (s * land.size_x_mm + c * land.size_y_mm) / 2,
    )


def solder_lands(part: Part) -> Part:
    """`part` with only the pads a fit by number should use. Where several
    pads share a number and some carry paste, the others are copper drawn
    as pads: ICARUS Rev B's chip antenna draws its strip and feed as pads
    1, 2 and 3 again, and averaging those in put the lands 0.7 mm away."""
    pasted = {
        land.number
        for land in part.lands
        if not _paste_only(land) and any(x.endswith(".Paste") for x in land.layers)
    }

    def keep(land: Land) -> bool:
        if land.number not in pasted or not land.number or land.pad_type != "smd":
            return True
        return any(x.endswith(".Paste") for x in land.layers)

    return replace(part, lands=tuple(land for land in part.lands if keep(land)))


def land_boxes(part: Part) -> tuple[Box, ...]:
    """The part's copper pads with the box round each, in the frame
    board_pads_for_matching gives, less paste apertures, unplated holes (an
    EasyEDA footprint draws those as holes, not pads) and vias inside
    another pad."""
    turn = part.rotation_deg or 0.0
    copper = [land for land in part.lands
              if land.pad_type != "np_thru_hole" and not _paste_only(land)]  # fmt: skip

    def via(land: Land) -> bool:
        return land.pad_type == "thru_hole" and any(
            pad.size_x_mm * pad.size_y_mm > land.size_x_mm * land.size_y_mm
            and abs(land.x_mm - pad.x_mm) <= _half_size(pad, turn)[0]
            and abs(land.y_mm - pad.y_mm) <= _half_size(pad, turn)[1]
            for pad in copper
            if pad is not land
        )

    return _boxes(part, tuple(land for land in copper if not via(land)))


def drilled_boxes(part: Part) -> tuple[Box, ...]:
    """Every hole the part's footprint drills, plated or not, in the same
    frame; none when it has no unplated one, and so draws no pegs."""
    if not any(land.pad_type == "np_thru_hole" for land in part.lands):
        return ()
    return _boxes(
        part,
        tuple(
            land
            for land in part.lands
            if land.pad_type in ("thru_hole", "np_thru_hole")
        ),
    )


def _boxes(part: Part, kept: tuple[Land, ...]) -> tuple[Box, ...]:
    turn = part.rotation_deg or 0.0
    up = 1 if part.side == "B" else -1  # as board_pads_for_matching has it
    out = []
    for pad, land in zip(board_pads_for_matching(replace(part, lands=kept)), kept):
        hx, hy = _half_size(land, turn)
        xs, ys = [-hx, hx], [-hy, hy]
        t = math.radians(land.rotation_deg - turn)
        for drawing in land.drawn:
            r = drawing.width_mm / 2
            for px, py in drawing.points:
                x = px * math.cos(t) + py * math.sin(t)
                y = up * (py * math.cos(t) - px * math.sin(t))
                xs += [x - r, x + r]
                ys += [y - r, y + r]
        _, cx, cy = pad
        out.append(Box(pad, (cx + min(xs), cy + min(ys)), (cx + max(xs), cy + max(ys))))
    return tuple(out)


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
        hx, hy = _half_size(pad, turn)
        return abs(via.x_mm - pad.x_mm) <= hx and abs(via.y_mm - pad.y_mm) <= hy

    def via(land) -> bool:
        return land.pad_type == "thru_hole" and any(
            pad is not land
            and pad.number == land.number
            and pad.size_x_mm * pad.size_y_mm > land.size_x_mm * land.size_y_mm
            and inside(land, pad)
            for pad in part.lands
        )

    keep = tuple(land for land in part.lands if not via(land) and not _paste_only(land))
    return board_pads_for_matching(replace(part, lands=keep))
