import math

from kforge.facts import LandFact
from kforge.facts.land_pattern import TwoPadLand, check_land_pattern

# --- TwoPadLand geometry ---------------------------------------------------


def test_two_pad_land_overall_size():
    # ICARUS's real IPC-7351B nominal land for the XL-0201UWC, C965789 -
    # ground truth, not invented numbers.
    land = TwoPadLand(pad_w_mm=0.30, pad_h_mm=0.35, pad_dx_mm=0.30)
    assert math.isclose(land.overall_x_mm, 0.90)
    assert math.isclose(land.overall_y_mm, 0.35)


def test_two_pad_land_pads_are_symmetric_and_sized():
    land = TwoPadLand(pad_w_mm=0.24, pad_h_mm=0.28, pad_dx_mm=0.17)
    pads = land.pads()
    assert pads == (
        (-0.17, 0.0, 0.24, 0.28),
        (0.17, 0.0, 0.24, 0.28),
    )


# --- check_land_pattern: independent geometry checks -----------------------


def _fact(pads, pad_count=None, mpn="TPS61165DBVR", footprint="SOT-23-6"):
    return LandFact(
        mpn=mpn,
        footprint=footprint,
        pad_count=pad_count if pad_count is not None else len(pads),
        pads=tuple(pads),
        source="test",
        verified_on="2026-01-01",
    )


def test_check_land_pattern_clean_ipc_land():
    # Real ICARUS numbers: IPC-7351B nominal, extends past the 0.65x0.35mm
    # body (an outer fillet), at the real 1.4mm pitch used on boards A1/A2.
    land = TwoPadLand(pad_w_mm=0.30, pad_h_mm=0.35, pad_dx_mm=0.30)
    fact = _fact(land.pads())
    problems = check_land_pattern(
        fact,
        body_x_mm=0.65,
        body_y_mm=0.35,
        expect_outer_fillet=True,
        pitch_mm=1.4,
    )
    assert problems == ()


def test_check_land_pattern_clean_datasheet_land():
    # Real ICARUS numbers: the manufacturer's recommended land, sitting
    # INSIDE the body outline (Level C, no outer fillet), at the real
    # 1.2mm pitch used on board B.
    land = TwoPadLand(pad_w_mm=0.24, pad_h_mm=0.28, pad_dx_mm=0.17)
    fact = _fact(land.pads())
    problems = check_land_pattern(
        fact,
        body_x_mm=0.65,
        body_y_mm=0.35,
        expect_outer_fillet=False,
        pitch_mm=1.2,
    )
    assert problems == ()


def test_check_land_pattern_flags_wrong_pad_count():
    fact = _fact([(-0.3, 0.0, 0.3, 0.3), (0.3, 0.0, 0.3, 0.3), (0.0, 0.5, 0.3, 0.3)])
    problems = check_land_pattern(
        fact, body_x_mm=0.65, body_y_mm=0.35, expect_outer_fillet=True
    )
    assert any("pad count" in p for p in problems)


def test_check_land_pattern_flags_asymmetry():
    # Pad 2 sits 0.1mm further out than pad 1 - a real bug class ICARUS's
    # own checker exists to catch (fetched geometry that isn't mirrored).
    fact = _fact([(-0.30, 0.0, 0.30, 0.35), (0.40, 0.0, 0.30, 0.35)])
    problems = check_land_pattern(
        fact, body_x_mm=0.65, body_y_mm=0.35, expect_outer_fillet=True
    )
    assert any("symmetric" in p for p in problems)


def test_check_land_pattern_flags_wrong_fillet_sign():
    land = TwoPadLand(
        pad_w_mm=0.30, pad_h_mm=0.35, pad_dx_mm=0.30
    )  # real outer-fillet land
    fact = _fact(land.pads())
    problems = check_land_pattern(
        fact, body_x_mm=0.65, body_y_mm=0.35, expect_outer_fillet=False
    )
    assert any("fillet" in p for p in problems)


def test_check_land_pattern_flags_collision_at_tight_pitch():
    land = TwoPadLand(pad_w_mm=0.30, pad_h_mm=0.35, pad_dx_mm=0.30)  # overall_x = 0.90
    fact = _fact(land.pads())
    problems = check_land_pattern(
        fact,
        body_x_mm=0.65,
        body_y_mm=0.35,
        expect_outer_fillet=True,
        pitch_mm=0.80,  # narrower than the land itself
    )
    assert any("COLLIDES" in p for p in problems)


def test_check_land_pattern_flags_gap_below_minimum():
    land = TwoPadLand(pad_w_mm=0.30, pad_h_mm=0.35, pad_dx_mm=0.30)  # overall_x = 0.90
    fact = _fact(land.pads())
    problems = check_land_pattern(
        fact,
        body_x_mm=0.65,
        body_y_mm=0.35,
        expect_outer_fillet=True,
        pitch_mm=1.0,  # gap = 0.10mm, below the 0.15mm JLCPCB minimum
        min_gap_mm=0.15,
    )
    assert any("gap" in p and "minimum" in p for p in problems)


def test_check_land_pattern_no_pitch_given_skips_collision_check():
    land = TwoPadLand(pad_w_mm=0.30, pad_h_mm=0.35, pad_dx_mm=0.30)
    fact = _fact(land.pads())
    problems = check_land_pattern(
        fact, body_x_mm=0.65, body_y_mm=0.35, expect_outer_fillet=True
    )
    assert problems == ()
