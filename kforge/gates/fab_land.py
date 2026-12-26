"""FAB-LAND: a placed part's actual pad geometry must match its measured
land-pattern fact, when one exists.

Origin: EasyEDA pad geometry has been wrong before - a footprint's pads
silently drifted from the datasheet's recommended land pattern. This gate
compares a part's actual PCB pad geometry against a `LandFact` measured
from the datasheet, keyed on the part's MPN and its footprint's name.

Land facts accumulate slowly, one measured datasheet at a time (see
kforge/facts/lands/), so this gate is NA on essentially every real board
today - that's the correct, deliberate starting state, not a gap.
"""

from __future__ import annotations

from kforge.facts import land_key, load_lands
from kforge.gates.base import Context, Finding, finish, na
from kforge.model import library_basename

# A flat 50um was 83% of the entire difference the ICARUS coupon exists to
# measure: its two lands for the same LED differ by 60um in pad width, so a
# land drawn 50um wrong passed - 21% of a 0.24mm pad. The tolerance scales with
# the pad for small parts and keeps the absolute cap for large ones, where 10%
# of a 3mm pad would be an absurd 300um.
_TOLERANCE_MM = 0.05
_TOLERANCE_FRACTION = 0.10
# Compared in integer nanometres. At exactly the documented tolerance the
# float comparison flipped on which decimal literals were typed: ICARUS found
# 0.40 - 0.35 evaluating to 0.050000000000000044, so a pad 50um out failed
# while one 49um out passed and neither was reproducible from the numbers.
_NM = 1_000_000


def _tolerance_nm(expected: tuple[float, float, float, float]) -> int:
    """Tolerance for this pad, in nanometres: a tenth of its smaller drawn
    dimension, capped at _TOLERANCE_MM."""
    smaller = min(abs(expected[2]), abs(expected[3]))
    scaled = (
        min(_TOLERANCE_MM, _TOLERANCE_FRACTION * smaller)
        if smaller
        else (_TOLERANCE_MM)
    )
    return round(scaled * _NM)


def _own_turn(part, land) -> float:
    """A pad's turn within its footprint, in [0, 180): the board file
    stores the footprint's placement angle added to it."""
    return round((land.rotation_deg - (part.rotation_deg or 0.0)) % 180.0, 3) % 180.0


def _oblique_pads(part) -> list[str]:
    return [
        f"pad {land.number} at {_own_turn(part, land):g} degrees"
        for land in part.lands
        if _own_turn(part, land) not in (0.0, 90.0)
    ]


def _pad_geometry(part) -> tuple[tuple[float, float, float, float], ...]:
    """Each pad's centre and size in its footprint's frame. A pad drawn
    0.8 x 0.3 and turned 90 degrees is the same copper as 0.3 x 0.8, so a
    quarter-turned pad's sizes are swapped before comparing."""
    return tuple(
        sorted(
            (land.x_mm, land.y_mm, land.size_y_mm, land.size_x_mm)
            if _own_turn(part, land) == 90.0
            else (land.x_mm, land.y_mm, land.size_x_mm, land.size_y_mm)
            for land in part.lands
            if _is_copper(land)
        )
    )


def _is_copper(land) -> bool:
    """A pad with copper. A paste aperture drawn as its own unnumbered pad
    on F.Paste only has none, and is not part of the land (dyad.ink's DSBGAs
    carry TI's square stencil openings that way). A pad that lists no layers
    is taken as copper."""
    return not land.layers or any("Cu" in layer for layer in land.layers)


def _mismatch(
    actual: tuple[tuple[float, float, float, float], ...],
    expected: tuple[tuple[float, float, float, float], ...],
) -> tuple[tuple[float, float, float, float], tuple[float, float, float, float]] | None:
    """The worst-offending (actual, expected) pad pair, or None if every
    dimension of every pad is within that pad's tolerance.

    "Worst" is measured in units of the pad's own tolerance, so a 30um error
    on a 0.24mm pad outranks a 40um one on a 3mm pad - the first is most of
    what that land was drawn to and the second is noise.
    """
    worst = None
    worst_ratio = 1.0
    for a, e in zip(actual, expected):
        tol_nm = _tolerance_nm(e)
        delta_nm = max(abs(round(av * _NM) - round(ev * _NM)) for av, ev in zip(a, e))
        ratio = delta_nm / tol_nm
        if delta_nm > tol_nm and ratio > worst_ratio:
            worst_ratio = ratio
            worst = (a, e)
    return worst


def _overlay_findings(ctx, kind: str):
    from kforge.gates.fab_rot import _overlay_findings as shared

    return shared(ctx, kind)


class FabLand:
    id = "FAB-LAND"
    what = "each part's pads match its measured land pattern, where one is on record"
    stages = frozenset({"fab"})
    origin = "EasyEDA pad geometry has been wrong before"

    def run(self, ctx: Context):
        if ctx.pcb is None:
            return na(self, "no pcb")

        lands = load_lands(ctx.repo)
        if not lands:
            return na(
                self,
                "no land facts recorded yet; they accumulate as datasheets are measured",
            )

        # Matched without the MPN's case, as load_lands keys them.
        by_key = {land_key(*key): fact for key, fact in lands.items()}
        design = ctx.load_pcb()

        findings = []
        checked = 0
        no_mpn = 0
        no_fact = 0
        for part in design.parts.values():
            if not part.mpn:
                # Distinct from "no fact recorded", and the difference matters:
                # one is a gap in the facts store, the other is a gap in the
                # board. Collapsing both into a silent skip is how a run
                # reports "checked" for parts it never looked at.
                if part.lands:
                    no_mpn += 1
                continue
            key = land_key(part.mpn, library_basename(part.footprint))
            if key not in by_key:
                # A fact recorded for one land says nothing about a part
                # placed on a different one - see kforge.facts.load_lands.
                no_fact += 1
                continue
            fact = by_key[key]
            checked += 1

            oblique = _oblique_pads(part)
            if oblique:
                # A land fact is axis-aligned; a pad turned some other way
                # has no width and height to hold against it.
                findings.append(
                    Finding(
                        key=part.ref,
                        detail=(
                            f"{part.mpn} on {library_basename(part.footprint)}: "
                            f"{', '.join(oblique)} in its footprint, which "
                            "FAB-LAND cannot compare with an axis-aligned land"
                        ),
                    )
                )
                continue

            actual = _pad_geometry(part)
            if len(actual) != fact.pad_count:
                findings.append(
                    Finding(
                        key=part.ref,
                        detail=(
                            f"{part.mpn} on {library_basename(part.footprint)}: pad count "
                            "mismatch - board has "
                            f"{len(actual)}, fact ({fact.source}) has {fact.pad_count}"
                        ),
                    )
                )
                continue

            worst = _mismatch(actual, fact.pads)
            if worst is not None:
                a, e = worst
                findings.append(
                    Finding(
                        key=part.ref,
                        detail=(
                            f"{part.mpn} on {library_basename(part.footprint)}: pad geometry "
                            f"mismatch vs {fact.source} - "
                            f"board pad (x={a[0]}, y={a[1]}, sx={a[2]}, sy={a[3]}) "
                            f"vs fact (x={e[0]}, y={e[1]}, sx={e[2]}, sy={e[3]})"
                        ),
                    )
                )

        findings += _overlay_findings(ctx, "land")

        skipped = []
        if no_mpn:
            skipped.append(
                f"{no_mpn} placed part(s) carry no MPN, which land facts key on"
            )
        if no_fact:
            skipped.append(f"{no_fact} have an MPN with no land fact recorded yet")
        detail = f"; {', '.join(skipped)}" if skipped else ""
        if not checked and not findings:
            # Nothing was compared. "PASS 0 part(s) checked" read as measured
            # and correct; it is a check that did not apply.
            return na(self, f"no placed part has a land fact to compare{detail}")
        return finish(
            self,
            ctx,
            findings,
            f"{checked} part(s) checked against land facts{detail}",
        )
