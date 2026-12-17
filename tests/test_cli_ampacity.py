from pathlib import Path

import pytest

from kforge import ForgeError
from kforge.cli.ampacity import run_ampacity_check, source_cluster
from kforge.model import Design, Land, Part, Stackup, Track


def _land(x, y, sx, sy, net=None):
    return Land(
        number="1", x_mm=x, y_mm=y, size_x_mm=sx, size_y_mm=sy, shape="rect", net=net
    )


def test_source_cluster_centres_on_matching_pads_only():
    part = Part(
        ref="J1",
        x_mm=100.0,
        y_mm=100.0,
        rotation_deg=0.0,
        lands=(
            _land(-1.0, 0.0, 0.6, 0.6, net="+12V"),
            _land(1.0, 0.0, 0.6, 0.6, net="+12V"),
            _land(0.0, 1.0, 0.6, 0.6, net="GND"),  # different net, excluded
        ),
    )
    d = Design(source=Path("x"), kind="pcb", parts={"J1": part})
    cx, cy, _ = source_cluster(d, "J1", "+12V")
    assert cx == 100.0 and cy == 100.0  # centroid of the two +12V pads only


def test_source_cluster_r_min_clears_every_matching_pad():
    part = Part(
        ref="J1",
        x_mm=0.0,
        y_mm=0.0,
        rotation_deg=0.0,
        lands=(
            _land(-2.0, 0.0, 0.6, 0.6, net="+12V"),
            _land(2.0, 0.0, 0.6, 0.6, net="+12V"),
        ),
    )
    d = Design(source=Path("x"), kind="pcb", parts={"J1": part})
    _, _, r_min = source_cluster(d, "J1", "+12V")
    # farthest pad edge is at 2.0 + 0.3 (half pad width) = 2.3, plus clearance
    assert r_min > 2.3


def test_source_cluster_missing_ref_raises():
    d = Design(source=Path("x"), kind="pcb", parts={})
    with pytest.raises(ForgeError, match="J1"):
        source_cluster(d, "J1", "+12V")


def test_source_cluster_no_matching_net_raises():
    part = Part(ref="J1", lands=(_land(0, 0, 0.6, 0.6, net="GND"),))
    d = Design(source=Path("x"), kind="pcb", parts={"J1": part})
    with pytest.raises(ForgeError, match="\\+12V"):
        source_cluster(d, "J1", "+12V")


# --- run_ampacity_check --------------------------------------------------


def _track_design():
    d = Design(
        source=Path("x"),
        kind="pcb",
        tracks=(Track(0, 0, 20, 0, width_mm=2.0, layer="F.Cu", net="+12V"),),
        parts={
            "J1": Part(
                ref="J1",
                x_mm=0.0,
                y_mm=0.0,
                lands=(_land(0.0, 0.0, 0.6, 0.6, net="+12V"),),
            )
        },
    )
    d.stackup = Stackup(copper_thickness_mm={"F.Cu": 0.035})
    return d


def test_run_ampacity_check_reports_margins():
    d = _track_design()
    result = run_ampacity_check(
        d,
        ("F.Cu",),
        "+12V",
        "J1",
        steady_a=0.5,
        fault_a=1.0,
        dt_c=10.0,
        r_max_mm=5.0,
        r_step_mm=0.5,
    )
    assert result.amps > 0
    assert result.steady_margin == pytest.approx(result.amps / 0.5)
    assert result.fault_margin == pytest.approx(result.amps / 1.0)


def test_run_ampacity_check_survives_fault_flag():
    d = _track_design()
    # A 2mm-wide trace easily carries a tiny fault current - survives.
    result = run_ampacity_check(
        d,
        ("F.Cu",),
        "+12V",
        "J1",
        steady_a=0.01,
        fault_a=0.02,
        dt_c=10.0,
        r_max_mm=5.0,
        r_step_mm=0.5,
    )
    assert result.survives_fault is True

    # An absurd fault current the trace can't carry - does not survive.
    result2 = run_ampacity_check(
        d,
        ("F.Cu",),
        "+12V",
        "J1",
        steady_a=50.0,
        fault_a=100.0,
        dt_c=10.0,
        r_max_mm=5.0,
        r_step_mm=0.5,
    )
    assert result2.survives_fault is False


def test_run_ampacity_check_stops_at_the_net_s_far_end():
    """c6l: a sweep run past the net's farthest pad crossed no copper and
    reported a 0.00 A bottleneck there."""

    def part(ref, x):
        land = Land("1", 0.0, 0.0, 1.0, 1.0, "rect", "smd", 0.0, "VBAT")
        return Part(ref=ref, x_mm=x, y_mm=0.0, side="F", lands=(land,))

    d = Design(
        source=Path("x"), kind="pcb",
        parts={"J1": part("J1", 0.0), "U1": part("U1", 10.0)},
        tracks=(Track(0.0, 0.0, 10.0, 0.0, 0.5, "F.Cu", "VBAT"),),
    )  # fmt: skip
    d.stackup = Stackup(copper_layers=("F.Cu",), copper_thickness_mm={"F.Cu": 0.035})
    result = run_ampacity_check(
        d, ("F.Cu",), "VBAT", "J1", steady_a=0.5, fault_a=1.0, dt_c=10.0,
        r_max_mm=20.0, r_step_mm=0.5,
    )  # fmt: skip
    assert result.r_max_mm == 10.0
    assert result.amps > 1.0
