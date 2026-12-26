"""FAB-IMPEDANCE holds a KiCad tuning profile's widths to the fab's own
calculator, stored as [[layup.trace]] facts."""

from __future__ import annotations

import json

import pytest

from kforge.facts import load_fab_profile
from kforge.gates.base import UNCHECKED_KEY, Context
from kforge.gates.fab_impedance import FabImpedance

BOARD = (
    "(kicad_pcb (version 20241229) (general (thickness 1.6))\n"
    '  (layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal)'
    ' (2 "B.Cu" signal)))\n'
)


def _board(
    tmp_path, profiles, classes, toml='fab = "jlcpcb"\n', layup="JLC04161H-7628"
):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(BOARD)
    pro = {
        "net_settings": {"classes": classes},
        "tuning_profiles": {
            "meta": {"version": 0},
            "tuning_profiles_impedance_geometric": profiles,
        },
    }
    pcb.with_suffix(".kicad_pro").write_text(json.dumps(pro))
    stackup = f'[board.stackup]\nlayup = "{layup}"\n' if layup else ""
    (tmp_path / "kforge.toml").write_text(f"[board]\n{toml}\n{stackup}")
    return FabImpedance().run(Context(repo=tmp_path, pcb=pcb))


def _profile(
    name="RF50",
    ohms=50.0,
    width_nm=358_600,
    layer="F.Cu",
    bottom="In1.Cu",
    gap_nm=0,
    kind=0,
):
    return {
        "profile_name": name,
        "type": kind,
        "target_impedance": ohms,
        "enable_time_domain_tuning": False,
        "layer_entries": [
            {
                "signal_layer": layer,
                "top_reference_layer": "",
                "bottom_reference_layer": bottom,
                "width": width_nm,
                "diff_pair_gap": gap_nm,
                "delay": 0,
            }
        ],
        "via_prop_delay": 0,
        "via_overrides": [],
    }


RF = [{"name": "RF", "tuning_profile": "RF50"}]


def test_jlcpcb_holds_its_calculators_width_on_its_standard_4_layer_build():
    layup = load_fab_profile("jlcpcb").layup("JLC04161H-7628")
    assert layup is not None
    row = next(t for t in layup.traces if t.ohms == 50 and t.layer == 1)
    assert row.refs == (2,)
    assert row.gap_mm is None
    assert row.width_mm == 0.3586
    assert "pcb-impedance-calculator" in row.source


def test_passes_a_profile_at_the_calculators_width(tmp_path):
    r = _board(tmp_path, [_profile()], RF)
    assert r.status == "pass", r.findings
    assert "1 profile layer(s)" in r.evidence


def test_fails_a_profile_at_kicads_own_width(tmp_path):
    """KiCad's closed form gives a different width for the same build."""
    r = _board(tmp_path, [_profile(width_nm=300_000)], RF)
    assert r.status == "fail"
    (f,) = r.findings
    assert f.key == "profile:RF50:F.Cu"
    assert "0.3 mm" in f.detail and "needs 0.3586 mm" in f.detail


def test_a_width_within_a_hundredth_of_a_millimetre_passes(tmp_path):
    r = _board(tmp_path, [_profile(width_nm=360_000)], RF)
    assert r.status == "pass", r.findings


def test_refuses_a_profile_with_no_calculator_row(tmp_path):
    """No estimate between rows: the refusal names the row to add."""
    pair = _profile(name="USB", ohms=90.0, width_nm=200_000, gap_nm=133_000, kind=1)
    r = _board(tmp_path, [pair], [{"name": "USB", "tuning_profile": "USB"}])
    assert r.status == "fail"
    (f,) = r.findings
    assert f.key == UNCHECKED_KEY
    assert (
        "90 ohm Differential Pair (Non coplanar), trace spacing 0.133 mm on L1 over L2"
        in f.detail
    )
    assert "[[layup.trace]]" in f.detail


def test_na_when_no_net_class_names_a_profile(tmp_path):
    r = _board(tmp_path, [_profile()], [{"name": "Default", "tuning_profile": ""}])
    assert r.status == "na"


def test_fails_profiles_in_use_without_a_layup(tmp_path):
    r = _board(tmp_path, [_profile()], RF, layup=None)
    assert [f.key for f in r.findings] == ["layup"]


def test_fails_a_profile_with_no_target_impedance(tmp_path):
    r = _board(tmp_path, [_profile(ohms=0)], RF)
    assert [f.key for f in r.findings] == ["profile:RF50"]
    assert "no target impedance" in r.findings[0].detail


def test_fails_a_class_naming_a_profile_that_is_not_defined(tmp_path):
    r = _board(tmp_path, [], RF)
    assert [f.key for f in r.findings] == ["profile:RF50"]


def test_the_bottom_layer_counts_from_the_top(tmp_path):
    """B.Cu on a 4-layer board is L4: it passes at the calculator's L4 width,
    and a row the facts lack is named L4 over L3, not L2 over L1."""
    r = _board(tmp_path, [_profile(layer="B.Cu", bottom="In2.Cu")], RF)
    assert r.status == "pass", r.findings
    pair = _profile(
        name="USB",
        ohms=90.0,
        width_nm=200_000,
        gap_nm=133_000,
        kind=1,
        layer="B.Cu",
        bottom="In2.Cu",
    )
    r = _board(tmp_path, [pair], [{"name": "USB", "tuning_profile": "USB"}])
    assert r.findings[0].key == UNCHECKED_KEY
    assert "on L4 over L3" in r.findings[0].detail


def test_passes_a_pair_at_the_calculators_width(tmp_path):
    """JLCPCB's calculator: 90 ohm pair, 5 mil spacing, L1 over L2 on
    JLC04161H-7628 is 8.61 mil."""
    pair = _profile(name="USB", ohms=90.0, width_nm=218_700, gap_nm=127_000, kind=1)
    r = _board(tmp_path, [pair], [{"name": "USB", "tuning_profile": "USB"}])
    assert r.status == "pass", r.findings


@pytest.mark.parametrize("name", ["JLC04161H-7628", "JLC04081H-3313"])
def test_every_jlcpcb_4_layer_trace_row_is_whole(name):
    """Each 4-layer build holds its 16 calculator rows, each with a source."""
    layup = load_fab_profile("jlcpcb").layup(name)
    assert layup is not None
    assert len(layup.traces) == 16
    for t in layup.traces:
        assert (t.gap_mm is None) == (t.ohms == 50), t
        assert f"L{t.layer} " in t.source and t.verified_on, t


def test_the_6_layer_build_follows_the_calculators_middle_prepreg():
    """The calculator and the order form disagree on the middle 7628 (0.2028
    against 0.2104 mm). The layup takes the calculator's figure, since its
    widths come from it, so L3 and L4 carry rows too."""
    layup = load_fab_profile("jlcpcb").layup("JLC06081H-2116")
    assert layup is not None
    assert layup.gaps[2][0].mm == 0.2028
    assert len(layup.traces) == 30
    assert {t.layer for t in layup.traces} == {1, 2, 3, 4, 5, 6}
    for layer, refs in ((3, (2, 4)), (4, (3, 5))):
        (se,) = [t for t in layup.traces if t.layer == layer and t.ohms == 50]
        assert tuple(se.refs) == refs
        assert se.width_mm == 0.1313
