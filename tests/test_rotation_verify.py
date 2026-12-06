from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.cli.rotation_verify import run_verify_rotation
from kforge.model import Design, Land, Part


def _sot23_6_part(ref="U2", lcsc="C205990"):
    # Two rows of three pads, pin 1 top-left - enough asymmetry to pin one
    # rotation, same shape used in test_rotation_match.py.
    xs = (-1.0, 0.0, 1.0)
    lands = tuple(
        Land(
            number=str(i + 1),
            x_mm=x,
            y_mm=-0.5,
            size_x_mm=0.4,
            size_y_mm=0.6,
            shape="rect",
        )
        for i, x in enumerate(xs)
    ) + tuple(
        Land(
            number=str(i + 4),
            x_mm=x,
            y_mm=0.5,
            size_x_mm=0.4,
            size_y_mm=0.6,
            shape="rect",
        )
        for i, x in enumerate(xs)
    )
    return Part(ref=ref, lcsc=lcsc, x_mm=10.0, y_mm=20.0, rotation_deg=0.0, lands=lands)


def _fetch_matching_kicad_exactly(part):
    """A fake EasyEDA fetch whose response, once parsed, is bit-for-bit the
    part's own KiCad pad layout - the "no correction needed" case.

    The Y sign matters and used to be wrong here: kforge.source.easyeda's
    parser negates Y itself, so emitting -y produced a MIRRORED fixture. Every
    assertion below then ran against a no-good-fit (residual 1.0mm) that still
    reported a correction of 0, and passed for the wrong reason.
    """

    def fetch(url: str) -> str:
        import json

        shape = [
            f"PAD~ELLIPSE~{land.x_mm / 0.254}~{land.y_mm / 0.254}~i~i~i~i~{land.number}~i"
            for land in part.lands
        ]
        return json.dumps(
            {
                "success": True,
                "result": {"packageDetail": {"dataStr": {"shape": shape}}},
            }
        )

    return fetch


def test_run_verify_rotation_matches_existing_fact():
    part = _sot23_6_part()
    d = Design(source=Path("x"), kind="pcb", parts={"U2": part})
    result = run_verify_rotation(
        d, "U2", fetch=_fetch_matching_kicad_exactly(part), existing_rotation=0
    )
    assert result.match.correction_deg == 0
    assert result.existing_rotation == 0
    assert result.agrees is True


def test_run_verify_rotation_flags_disagreement():
    part = _sot23_6_part()
    d = Design(source=Path("x"), kind="pcb", parts={"U2": part})
    result = run_verify_rotation(
        d, "U2", fetch=_fetch_matching_kicad_exactly(part), existing_rotation=180
    )
    assert result.match.correction_deg == 0
    assert result.agrees is False


def test_run_verify_rotation_no_existing_fact_is_none():
    part = _sot23_6_part()
    d = Design(source=Path("x"), kind="pcb", parts={"U2": part})
    result = run_verify_rotation(d, "U2", fetch=_fetch_matching_kicad_exactly(part))
    assert result.existing_rotation is None
    assert result.agrees is None


def test_run_verify_rotation_reports_other_footprints_sharing_lcsc():
    # Same shape as the ICARUS coupon's C965789: one LCSC, two lands.
    part = _sot23_6_part(ref="D1", lcsc="C965789")
    part = Part(
        ref="D1", lcsc="C965789", footprint="coupon:LED-0201-ipc", lands=part.lands
    )
    other = Part(
        ref="D1001",
        lcsc="C965789",
        footprint="coupon:LED-0201-datasheet",
        lands=part.lands,
    )
    unrelated = Part(ref="D1002", lcsc="C1", footprint="coupon:LED-0201-datasheet")
    d = Design(
        source=Path("x"),
        kind="pcb",
        parts={"D1": part, "D1001": other, "D1002": unrelated},
    )
    result = run_verify_rotation(d, "D1", fetch=_fetch_matching_kicad_exactly(part))
    assert result.footprint == "coupon:LED-0201-ipc"
    assert result.other_footprints == (("coupon:LED-0201-datasheet", 1),)


def test_run_verify_rotation_no_other_footprints_when_lcsc_unique():
    part = _sot23_6_part()
    d = Design(source=Path("x"), kind="pcb", parts={"U2": part})
    result = run_verify_rotation(d, "U2", fetch=_fetch_matching_kicad_exactly(part))
    assert result.other_footprints == ()


def test_run_verify_rotation_missing_ref_raises():
    d = Design(source=Path("x"), kind="pcb", parts={})
    with pytest.raises(ForgeError, match="U2"):
        run_verify_rotation(d, "U2", fetch=lambda url: "{}")


def test_run_verify_rotation_no_lcsc_raises():
    part = Part(ref="U2", lcsc=None, lands=(Land("1", 0, 0, 0.4, 0.4, "rect"),))
    d = Design(source=Path("x"), kind="pcb", parts={"U2": part})
    with pytest.raises(ForgeError, match="LCSC"):
        run_verify_rotation(d, "U2", fetch=lambda url: "{}")


def test_back_side_pads_are_un_mirrored_before_matching():
    """A footprint placed on B.Cu stores its pads mirrored in Y against the
    library's canonical front-side frame. Verified locally against KiCad's own
    PinHeader_1x07_P1.27mm_Vertical_SMD_Pin1Left, whose pad 1 is at
    (-1.5, -3.81): the ICARUS coupon's back-side J1 stores (-1.5, +3.81).

    Matching without un-mirroring compares a reflection against the real
    thing, and no rotation undoes a reflection - so every angle fits badly and
    the part reads as "wrong part". ICARUS hit exactly this on a 61-pad QFN: a
    flat ~4.97mm residual at all four angles, 4.9um once un-mirrored.
    """
    from kforge.cli.rotation_verify import board_pads_for_matching
    from kforge.model import Land, Part

    lands = (
        Land(
            number="1", x_mm=-1.5, y_mm=3.81, size_x_mm=3, size_y_mm=0.65, shape="rect"
        ),
        Land(
            number="7", x_mm=-1.5, y_mm=-3.81, size_x_mm=3, size_y_mm=0.65, shape="rect"
        ),
    )
    back = Part(ref="J1", side="B", lands=lands)
    front = Part(ref="J2", side="F", lands=lands)

    # Canonical Y-up frame has pad 1 at (-1.5, +3.81).
    assert {n: y for n, _, y in board_pads_for_matching(back)}["1"] == 3.81
    assert {n: y for n, _, y in board_pads_for_matching(front)}["1"] == -3.81


def test_verify_rotation_judges_the_fit_by_the_board_s_own_pad_sizes():
    """The part's lands give the pad sizes the fit is
    judged against; 0.4 x 0.6 pads with no offset fit with nothing to spare
    used."""
    part = _sot23_6_part()
    d = Design(source=Path("x.kicad_pcb"), kind="pcb", parts={"U2": part})
    result = run_verify_rotation(d, "U2", fetch=_fetch_matching_kicad_exactly(part))
    assert result.match.worst_pad_fraction == pytest.approx(0.0, abs=1e-6)
