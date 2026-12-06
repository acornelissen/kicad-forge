"""Generate and independently check two-pad chip land patterns (0201/0402-
style symmetric footprints), before they become a trusted `LandFact`.

Ported from ICARUS's land.py/check_land.py (coupon-mono/scripts/), the only
real example of this pattern kforge has seen: a datasheet's recommended land
compared against IPC-7351B nominal for the same part, checked for symmetry,
correct fillet direction, and - "the check that actually matters" per the
original script - real collision against a neighbour at a given pitch. A
land pattern fetched from EasyEDA has passed every other sanity check here
before while placing adjacent pads 0.127mm into each other; nothing but
multiplying out the real pitch catches that.

`check_land_pattern` deliberately re-derives everything from the LandFact's
own `pads` tuple rather than trusting the TwoPadLand that generated it - the
same discipline as check_land.py re-parsing a written .kicad_mod from disk
instead of trusting land.py's in-memory belief. Body dimensions and the
expected fillet direction are supplied by the caller, typed in from the
datasheet, not imported from wherever the land came from - agreeing with
the generator by construction is exactly the failure this exists to catch.
"""

from __future__ import annotations

from dataclasses import dataclass

from kforge.facts import LandFact

Pad = tuple[float, float, float, float]  # (x_mm, y_mm, size_x_mm, size_y_mm)


@dataclass(frozen=True)
class TwoPadLand:
    """A symmetric two-pad chip land, both pads centred on Y=0 at +-pad_dx."""

    pad_w_mm: float
    pad_h_mm: float
    pad_dx_mm: float  # centre-to-centre half-spacing

    @property
    def overall_x_mm(self) -> float:
        return 2 * (self.pad_dx_mm + self.pad_w_mm / 2)

    @property
    def overall_y_mm(self) -> float:
        return self.pad_h_mm

    def pads(self) -> tuple[Pad, Pad]:
        return (
            (-self.pad_dx_mm, 0.0, self.pad_w_mm, self.pad_h_mm),
            (self.pad_dx_mm, 0.0, self.pad_w_mm, self.pad_h_mm),
        )


def check_land_pattern(
    fact: LandFact,
    *,
    body_x_mm: float,
    body_y_mm: float,
    expect_outer_fillet: bool,
    pitch_mm: float | None = None,
    min_gap_mm: float = 0.15,
) -> tuple[str, ...]:
    """Independent problems with `fact`, or `()` if it's clean. Re-derives
    the overall envelope, symmetry, and fillet direction from `fact.pads`
    alone. When `pitch_mm` is given (the real board's centre-to-centre
    spacing to this land's nearest same-net-free neighbour), also checks
    the land doesn't collide with - or crowd - that neighbour.

    `body_y_mm` is accepted for symmetry with `body_x_mm` and to document
    the datasheet body size alongside the fillet check, but the fillet
    itself - like the real ICARUS check this is ported from - is only
    ever measured along X, the axis the two pads sit on."""
    problems: list[str] = []
    pads = fact.pads

    if len(pads) != 2:
        return (f"pad count: expected 2 for a two-pad chip land, got {len(pads)}",)

    left = min(x - sx / 2 for x, _, sx, _ in pads)
    right = max(x + sx / 2 for x, _, sx, _ in pads)
    top = min(y - sy / 2 for _, y, _, sy in pads)
    bottom = max(y + sy / 2 for _, y, _, sy in pads)
    overall_x = right - left

    if abs(left + right) > 1e-6:
        problems.append(f"not symmetric about x: {left:.4f} to {right:.4f}")
    if abs(top + bottom) > 1e-6:
        problems.append(f"not symmetric about y: {top:.4f} to {bottom:.4f}")

    fillet_x_mm = (overall_x - body_x_mm) / 2
    if expect_outer_fillet and fillet_x_mm <= 0:
        problems.append(f"expected an outer fillet, got {fillet_x_mm:+.4f}mm")
    if not expect_outer_fillet and fillet_x_mm >= 0:
        problems.append(
            f"expected a Level C land (no outer fillet) inside the body, "
            f"got fillet {fillet_x_mm:+.4f}mm"
        )

    if pitch_mm is not None:
        gap = pitch_mm - overall_x
        if gap <= 0:
            problems.append(
                f"COLLIDES with a neighbour at {pitch_mm}mm pitch, overlap {-gap:.4f}mm"
            )
        elif gap < min_gap_mm:
            problems.append(
                f"gap {gap:.4f}mm at {pitch_mm}mm pitch below the {min_gap_mm}mm minimum"
            )

    return tuple(problems)
