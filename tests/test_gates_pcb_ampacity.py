import pytest

from kforge.gates.base import Context
from kforge.gates.pcb_ampacity import PcbAmpacity

_STACKUP = (
    '  (setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035))\n'
    '    (layer "B.Cu" (type "copper") (thickness 0.035))))\n'
)


def _board(tmp_path, width, *, stackup=_STACKUP, load=True):
    """J1 feeds VBAT down a 20 mm track of `width` to U1's pad."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229)\n  (layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n'
        + stackup
        + '  (footprint "Conn" (layer "F.Cu") (at 0 0)\n'
        '    (property "Reference" "J1")\n'
        '    (pad "1" smd rect (at 0 0) (size 1.5 1.5) (net "VBAT")))\n'
        + (
            '  (footprint "Chip" (layer "F.Cu") (at 20 0)\n'
            '    (property "Reference" "U1")\n'
            '    (pad "1" smd rect (at 0 0) (size 1.5 1.5) (net "VBAT")))\n'
            if load
            else ""
        )
        + f'  (segment (start 0 0) (end 20 0) (width {width}) (layer "F.Cu") (net "VBAT")))\n'
    )
    return pcb


def _run(tmp_path, pcb, nets):
    (tmp_path / "kforge.toml").write_text(nets)
    return PcbAmpacity().run(Context(repo=tmp_path, pcb=pcb))


_VBAT = '[nets.VBAT]\namps = 1.0\nsource = "J1"\n'


def test_na_when_no_net_declares_a_current(tmp_path):
    pcb = _board(tmp_path, 0.25)
    r = _run(tmp_path, pcb, "[nets.VBAT]\nvolts = 4.2\n")
    assert r.status == "na"


def test_a_track_too_thin_for_the_net_s_current_fails(tmp_path):
    """c6l: a VBAT with 2 A peaks took its class's 0.25 mm minimum. At
    10 K, 0.25 mm of 35 um copper carries about 0.9 A."""
    r = _run(tmp_path, _board(tmp_path, 0.25), _VBAT)
    assert r.status == "fail"
    (f,) = r.findings
    assert f.key == "VBAT"
    assert "J1" in f.detail and "must carry 1 A (amps)" in f.detail


def test_a_wide_enough_track_passes_with_its_margin(tmp_path):
    r = _run(tmp_path, _board(tmp_path, 0.5), _VBAT)
    assert r.status == "pass", r.findings
    assert "least margin" in r.evidence and "VBAT" in r.evidence


def test_fault_amps_is_the_figure_held_when_given(tmp_path):
    pcb = _board(tmp_path, 0.5)
    r = _run(tmp_path, pcb, _VBAT + "fault_amps = 3.0\n")
    assert r.status == "fail"
    assert "must carry 3 A (fault_amps)" in r.findings[0].detail


def test_a_higher_rise_lets_the_same_copper_carry_more(tmp_path):
    pcb = _board(tmp_path, 0.25)
    assert _run(tmp_path, pcb, _VBAT + "rise_k = 40\n").status == "pass"


@pytest.mark.parametrize(
    ("source", "load", "says"),
    [("J9", True, "J9, is not on this board"), ("J1", False, "no part but J1")],
)
def test_a_source_that_cannot_be_measured_from_is_a_finding(
    tmp_path, source, load, says
):
    pcb = _board(tmp_path, 0.5, load=load)
    r = _run(tmp_path, pcb, f'[nets.VBAT]\namps = 1.0\nsource = "{source}"\n')
    assert r.status == "fail"
    assert says in r.findings[0].detail


def test_a_board_with_no_copper_thickness_cannot_be_checked(tmp_path):
    """Without a thickness the copper carries nothing: the gate must not
    report a narrow net, nor pass."""
    pcb = _board(tmp_path, 0.5, stackup="")
    r = _run(tmp_path, pcb, _VBAT)
    assert r.status == "fail"
    assert r.findings[0].key == "stackup"
