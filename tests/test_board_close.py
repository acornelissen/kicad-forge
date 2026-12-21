"""route closes a pad Freerouting leaves open next to its own net's track
with one straight stub, when the stub keeps every rule (kforge.board.close_plan)."""

import shutil
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).parent.parent / "examples" / "qwiic-power"


def _mm(x: float) -> int:
    return round(x * 1e6)


def _open_j2_4(tmp_path: Path, extra=(), y: float = 31.2) -> Path:
    """The example with J2:4 (SCL) cut off, and its net's other copper
    passing below it as a track whose nearest point to the pad is its
    middle: the landing Freerouting 2.4.1 drops (see close_plan)."""
    from kforge.board import _run
    from kforge.board.edits import AddTrack, Remove, routed_items, to_json

    for suffix in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(EXAMPLE / f"qwiic-power{suffix}", tmp_path / f"b{suffix}")
    pcb = tmp_path / "b.kicad_pcb"
    stub = [
        i for i in routed_items(pcb)
        if i.net == "SCL" and i.ends == (_mm(40.5), _mm(28.9438), _mm(40.5), _mm(32.5))
    ]  # fmt: skip
    assert len(stub) == 1
    edits = [
        Remove((stub[0].uuid,)),
        AddTrack(
            (_mm(40.5), _mm(28.9438)), (_mm(38.0), _mm(y)), _mm(0.2), "F.Cu", "SCL"
        ),
        AddTrack((_mm(38.0), _mm(y)), (_mm(42.5), _mm(y)), _mm(0.2), "F.Cu", "SCL"),
        *extra,
    ]
    _run({"pcb": str(pcb), "edits": to_json(edits)}, "apply")
    return pcb


@pytest.mark.kicad
def test_an_open_pad_is_closed_by_a_straight_stub_to_the_middle_of_its_nets_track(
    tmp_path,
):
    from kforge.board.clearance import Rules
    from kforge.board.close_plan import plan_close
    from kforge.board.edits import AddTrack

    pcb = _open_j2_4(tmp_path)
    plan = plan_close(pcb, ["SCL"])
    width = Rules(pcb).track_width("SCL")
    assert plan.edits == [
        AddTrack((_mm(40.5), _mm(32.5)), (_mm(40.5), _mm(31.2)), width, "F.Cu", "SCL")
    ]
    assert plan.open == []


@pytest.mark.kicad
def test_a_stub_that_would_break_a_clearance_is_refused_and_the_pad_named(tmp_path):
    """A GND track across the way, between the pad (down to y 31.725) and
    the SCL track (up to y 31.3): the stub would cross it."""
    from kforge.board.close_plan import plan_close
    from kforge.board.edits import AddTrack

    across = AddTrack(
        (_mm(40.0), _mm(31.5)), (_mm(41.0), _mm(31.5)), _mm(0.1), "F.Cu", "GND"
    )
    pcb = _open_j2_4(tmp_path, [across])
    plan = plan_close(pcb, ["SCL"])
    assert plan.edits == []
    assert plan.open == ["J2:4"]


@pytest.mark.kicad
def test_a_whole_net_gets_no_stub(tmp_path):
    from kforge.board.close_plan import plan_close

    for suffix in (".kicad_pcb", ".kicad_pro"):
        shutil.copy(EXAMPLE / f"qwiic-power{suffix}", tmp_path / f"b{suffix}")
    plan = plan_close(tmp_path / "b.kicad_pcb", ["SCL", "SDA", "3V3"])
    assert plan.edits == [] and plan.open == []


@pytest.mark.kicad
def test_route_closes_the_pad_and_keeps_the_stub_through_drc(tmp_path):
    from kforge.board import _close_open_pads, _whole_nets
    from kforge.board.edits import routed_items

    pcb = _open_j2_4(tmp_path)
    assert _whole_nets(pcb, ["SCL"]) == []
    closed, still_open = _close_open_pads(pcb, ["SCL"])
    assert (closed, still_open) == (["J2:4"], [])
    assert _whole_nets(pcb, ["SCL"]) == ["SCL"]
    ends = {i.ends for i in routed_items(pcb) if i.net == "SCL"}
    assert (_mm(40.5), _mm(32.5), _mm(40.5), _mm(31.2)) in ends


def _cap_mm(pcb: Path) -> float:
    """The longest stub close_plan lays from J2:4 straight up to the 0.2 mm
    SCL track: the pad's half-extent that way (0.775 mm), then a track of
    SCL's class with its clearance on both sides, then the track's half
    width."""
    from kforge.board.clearance import Rules

    rules = Rules(pcb)
    clearance = rules.netclass("SCL")[1] / 1e6
    return 0.775 + 2 * clearance + rules.track_width("SCL") / 1e6 + 0.1


@pytest.mark.kicad
def test_a_stub_just_under_the_cap_is_laid(tmp_path):
    from kforge.board.close_plan import plan_close

    cap = _cap_mm(EXAMPLE / "qwiic-power.kicad_pcb")
    pcb = _open_j2_4(tmp_path, y=32.5 - (cap - 0.01))
    plan = plan_close(pcb, ["SCL"])
    assert [(e.start, e.end) for e in plan.edits] == [
        ((_mm(40.5), _mm(32.5)), (_mm(40.5), _mm(32.5 - (cap - 0.01))))
    ]
    assert plan.open == []


@pytest.mark.kicad
def test_a_gap_just_over_the_cap_is_left_and_named_with_its_length(tmp_path):
    """A longer gap is routing space another track could use: the router's
    call, or a person's, not a contact it missed."""
    from kforge.board.close_plan import plan_close

    cap = _cap_mm(EXAMPLE / "qwiic-power.kicad_pcb")
    pcb = _open_j2_4(tmp_path, y=32.5 - (cap + 0.01))
    plan = plan_close(pcb, ["SCL"])
    assert plan.edits == []
    assert plan.open == [f"J2:4 ({cap + 0.01:.3f} mm to SCL's track, over {cap:.3f})"]
