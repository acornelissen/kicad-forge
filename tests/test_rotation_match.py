import math

import pytest

from kforge.model.rotation_match import best_fit_rotation


def _rot(x, y, deg):
    t = math.radians(deg)
    return (x * math.cos(t) - y * math.sin(t), x * math.sin(t) + y * math.cos(t))


def _sot23_6_kicad():
    # Two rows of three pads, KiCad's own frame - a stand-in shape, not a
    # real footprint, just needs enough asymmetry to pin one rotation.
    xs = (-1.0, 0.0, 1.0)
    return tuple(
        (str(i + 1), x, y) for i, (x, y) in enumerate((x, -0.5) for x in xs)
    ) + tuple((str(i + 4), x, y) for i, (x, y) in enumerate((x, 0.5) for x in xs))


def test_best_fit_rotation_identity_is_zero_degrees():
    pads = _sot23_6_kicad()
    m = best_fit_rotation(pads, pads)
    assert m.correction_deg == 0
    assert m.residual_mm is not None and m.residual_mm < 1e-9
    assert m.note == "ok"


def test_best_fit_rotation_finds_known_rotation():
    kicad = _sot23_6_kicad()
    # EasyEDA drew the same part turned 270 degrees from KiCad's frame:
    # the rotation mapping KiCad onto EasyEDA is 270, so the CPL
    # correction to ADD to the KiCad angle is (-270) % 360 = 90.
    easyeda = tuple((n, *_rot(x, y, 270)) for n, x, y in kicad)
    m = best_fit_rotation(kicad, easyeda)
    assert m.correction_deg == 90
    assert m.residual_mm is not None and m.residual_mm < 1e-6


def test_best_fit_rotation_reports_residual_for_a_near_match():
    kicad = _sot23_6_kicad()
    easyeda = tuple((n, x + 0.02, y) for n, x, y in kicad)  # tiny real-world jitter
    m = best_fit_rotation(kicad, easyeda)
    assert m.correction_deg == 0
    assert m.residual_mm is not None and 0 < m.residual_mm < 0.05
    assert m.note == "ok"


def test_best_fit_rotation_flags_poor_fit_at_every_angle():
    kicad = _sot23_6_kicad()
    easyeda = tuple((n, x * 3, y * 3) for n, x, y in kicad)  # different part entirely
    m = best_fit_rotation(kicad, easyeda)
    assert "NO GOOD FIT" in m.note


def test_best_fit_rotation_flags_ambiguous_near_tie():
    # A real footprint at 40 degrees off-axis sits almost equidistant
    # between the 0 and 90 candidates - neither is a clean winner, so this
    # must be flagged rather than silently rounded to one of them.
    kicad = tuple((n, x * 0.3, y * 0.3) for n, x, y in _sot23_6_kicad())
    easyeda = tuple((n, *_rot(x, y, 40)) for n, x, y in kicad)
    m = best_fit_rotation(kicad, easyeda)
    assert "AMBIGUOUS" in m.note
    assert m.margin_mm is not None and m.margin_mm < 0.15


def test_best_fit_rotation_no_common_pad_numbers():
    kicad = (("1", 0.0, 0.0), ("2", 1.0, 0.0))
    easyeda = (("A", 0.0, 0.0), ("B", 1.0, 0.0))
    m = best_fit_rotation(kicad, easyeda)
    assert m.correction_deg is None
    assert m.note == "no pad numbers in common"


def test_best_fit_rotation_collapses_duplicate_pad_numbers():
    # A part like a switch reports the same pad number twice (both halves
    # of one physical pin) - collapse to the centroid, don't error.
    kicad = (("1", -1.0, 0.0), ("1", -1.0, 0.2), ("2", 1.0, 0.0), ("2", 1.0, 0.2))
    easyeda = (("1", -1.0, 0.1), ("2", 1.0, 0.1))
    m = best_fit_rotation(kicad, easyeda)
    assert m.correction_deg == 0
    assert m.n_pads == 2


def _reflected(pads):
    return tuple((n, x, -y) for n, x, y in pads)


def test_a_reflection_is_named_as_a_frame_error_not_a_wrong_part():
    """ICARUS asked for this and they were right about the need: saying
    "wrong part?" to someone holding the right part costs hours. Their
    proposed signal was a FLAT residual across all four angles. That symptom
    is real but does not discriminate - 159 of 200 random unrelated pad pairs
    are equally flat - so this tests the hypothesis instead: un-mirror and
    refit. If that fits, it was the frame."""
    from kforge.model.rotation_match import best_fit_rotation

    qfn = tuple(
        (str(i), x, y)
        for i, (x, y) in enumerate(
            [(-3.5, 2.8), (-3.5, 1.4), (-3.5, 0.0), (2.1, -3.5), (3.5, 1.4)]
        )
    )
    m = best_fit_rotation(_reflected(qfn), qfn)
    assert m.correction_deg is None
    assert "MIRRORED FRAME" in m.note
    assert "un-mirroring in Y fits to 0.000mm" in m.note


def test_a_bad_fit_reports_no_correction_at_all():
    """A number here is worse than nothing: it is what gets recorded as a
    fact and rotates a panel."""
    from kforge.model.rotation_match import best_fit_rotation

    a = (("1", -1.0, 0.0), ("2", 1.0, 0.0), ("3", 0.0, 4.0))
    b = (("1", -1.0, 0.0), ("2", 1.0, 0.0), ("3", 0.0, 0.5))
    assert best_fit_rotation(a, b).correction_deg is None


def test_a_genuinely_different_part_still_reads_as_a_bad_fit():
    from kforge.model.rotation_match import best_fit_rotation

    a = (("1", -1.0, 0.0), ("2", 1.0, 0.0), ("3", 0.0, 4.0))
    b = (("1", -1.0, 0.0), ("2", 1.0, 0.0), ("3", 0.0, 0.5))
    m = best_fit_rotation(a, b)
    assert m.correction_deg is None
    assert "wrong part" in m.note.lower()


def test_origin_offset_finds_where_easyeda_puts_its_origin():
    """KiCad's footprint has its origin on pad 1; EasyEDA's has it at the
    body centre and is drawn turned 270 degrees. Once EasyEDA's pads sit on
    KiCad's, its origin lands at the body centre, (1.0, 0.0) in KiCad's own
    frame: the CPL must place that point, not KiCad's origin."""
    from kforge.model.rotation_match import origin_offset

    centred = _sot23_6_kicad()
    kicad = tuple((n, x + 1.0, y) for n, x, y in centred)  # origin on the left
    easyeda = tuple((n, *_rot(x, y, 270)) for n, x, y in centred)
    m = best_fit_rotation(kicad, easyeda)
    assert m.correction_deg is not None
    dx, dy = origin_offset(kicad, easyeda, m.correction_deg)
    assert (dx, dy) == (pytest.approx(1.0), pytest.approx(0.0, abs=1e-9))


def _half(pads, hx, hy):
    return {n: (hx, hy) for n, _, _ in pads}


def test_a_longer_land_still_fits_when_every_pad_centre_is_on_its_pad():
    """EasyEDA draws C908233's SMA land 0.7 mm longer
    than KiCad's, a 0.565 mm mean residual, over the flat 0.35 mm limit, on
    pads 2.5 mm long: every EasyEDA pad centre still lands on KiCad's pad.
    Judged by the pads it sits on, it fits."""
    kicad = (("1", -2.0, 0.0), ("2", 2.0, 0.0))
    easyeda = (("1", -2.565, 0.0), ("2", 2.565, 0.0))
    assert "NO GOOD FIT" in best_fit_rotation(kicad, easyeda).note  # flat limit
    m = best_fit_rotation(kicad, easyeda, _half(kicad, 1.25, 0.85))
    assert m.correction_deg == 0
    assert m.note == "ok"
    assert m.worst_pad_fraction == pytest.approx(0.565 / 1.25)


def test_a_small_offset_on_a_tiny_pad_does_not_fit():
    """The flat limit passed a 0.2 mm miss on an 0201's 0.24 mm pads, which
    puts every EasyEDA pad centre off KiCad's copper."""
    kicad = (("1", -0.17, 0.0), ("2", 0.17, 0.0), ("3", 0.0, 0.3))
    easyeda = (("1", -0.37, 0.0), ("2", 0.37, 0.0), ("3", 0.0, 0.3))
    assert best_fit_rotation(kicad, easyeda).note == "ok"  # flat limit
    m = best_fit_rotation(kicad, easyeda, _half(kicad, 0.12, 0.14))
    assert m.correction_deg is None
    assert "NO GOOD FIT" in m.note and "off its KiCad pad" in m.note


def test_a_mirrored_footprint_is_still_named_when_pad_sizes_are_known():
    kicad = _sot23_6_kicad()
    easyeda = tuple((n, x, -y) for n, x, y in kicad)
    m = best_fit_rotation(kicad, easyeda, _half(kicad, 0.2, 0.3))
    assert m.correction_deg is None
    assert "MIRRORED FRAME" in m.note


# A SOT-23-3 as two libraries draw it, both centred on the body: KiCad's
# rows at +-1.05 mm (TI's DBZ0003A land), EasyEDA's at +-1.14 mm (C140921).
_SOT23_3_KICAD = (("1", -1.05, 0.95), ("2", -1.05, -0.95), ("3", 1.05, 0.0))
_SOT23_3_EASYEDA = (("1", -1.14, 0.95), ("2", -1.14, -0.95), ("3", 1.14, 0.0))


def test_pad_averages_misplace_the_origin_when_rows_differ_in_spread():
    """Two pads on one side and one on the other pull the pads' average
    toward the pair, and by more on the wider drawing: 0.03 mm here, though
    both origins sit on the body centre. The midpoint of the pads' extent
    does not move, so the two estimates disagree and say so."""
    from kforge.model.rotation_match import origin_by_extent, origin_offset

    m = best_fit_rotation(_SOT23_3_KICAD, _SOT23_3_EASYEDA)
    assert m.correction_deg == 0
    dx, _ = origin_offset(_SOT23_3_KICAD, _SOT23_3_EASYEDA, 0)
    assert dx == pytest.approx(0.03)
    assert origin_by_extent(_SOT23_3_KICAD, _SOT23_3_EASYEDA, 0) == (
        pytest.approx(0.0, abs=1e-9),
        pytest.approx(0.0, abs=1e-9),
    )


def test_origin_by_extent_follows_the_turn():
    """The extent is taken in each footprint's own frame, so it must agree
    with origin_offset wherever the pads are symmetric, turned or not."""
    from kforge.model.rotation_match import origin_by_extent, origin_offset

    centred = _sot23_6_kicad()
    kicad = tuple((n, x + 1.0, y) for n, x, y in centred)
    easyeda = tuple((n, *_rot(x + 0.3, y - 0.2, 270)) for n, x, y in centred)
    m = best_fit_rotation(kicad, easyeda)
    assert m.correction_deg is not None
    a = origin_offset(kicad, easyeda, m.correction_deg)
    b = origin_by_extent(kicad, easyeda, m.correction_deg)
    assert b == (pytest.approx(a[0]), pytest.approx(a[1]))
