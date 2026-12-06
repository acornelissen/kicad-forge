"""SCH-ERC and FAB-ERC: KiCad's ERC, split the way the golden gates are.

A label on only one pin is how an ERC report looks while a board is being
captured sheet by sheet: the net's other end is on a sheet not drawn yet.
SCH-ERC tolerates exactly that and refuses everything else; FAB-ERC refuses
exactly that, so nothing ships with a net that goes nowhere.
"""

from pathlib import Path

import pytest

from kforge.gates.base import Context
from kforge.gates.erc import FabErc, SchErc

FIX = Path(__file__).parent / "fixtures" / "lib_symbols"


def report(*violations):
    return {
        "sheets": [
            {
                "path": "/",
                "violations": [
                    {
                        "type": t,
                        "severity": sev,
                        "description": t.replace("_", " "),
                        "items": [{"description": item}],
                    }
                    for t, sev, item in violations
                ],
            }
        ]
    }


def ctx_with(tmp_path, monkeypatch, rep):
    monkeypatch.setattr(Context, "erc_report", lambda self: rep)
    return Context(repo=tmp_path, sch=Path("x.kicad_sch"))


def test_sch_erc_passes_a_clean_report(tmp_path, monkeypatch):
    assert SchErc().run(ctx_with(tmp_path, monkeypatch, report())).status == "pass"


def test_sch_erc_tolerates_a_label_whose_other_end_is_not_drawn_yet(
    tmp_path, monkeypatch
):
    rep = report(("isolated_pin_label", "warning", "Global Label 'SPI_SCLK'"))
    r = SchErc().run(ctx_with(tmp_path, monkeypatch, rep))
    assert r.status == "pass"
    assert "1 tolerated" in r.evidence


def test_sch_erc_refuses_everything_else_whatever_its_severity(tmp_path, monkeypatch):
    """Severity is a lie: a warning can be the bug."""
    rep = report(
        ("pin_not_connected", "error", "Symbol U1 Pin 3"),
        ("lib_symbol_issues", "warning", "Symbol J3 [FH34SRJ]"),
    )
    r = SchErc().run(ctx_with(tmp_path, monkeypatch, rep))
    assert r.status == "fail"
    assert sorted(f.key for f in r.findings) == [
        "lib_symbol_issues:Symbol J3 [FH34SRJ]",
        "pin_not_connected:Symbol U1 Pin 3",
    ]


def test_fab_erc_refuses_the_label_sch_erc_tolerated(tmp_path, monkeypatch):
    rep = report(("isolated_pin_label", "warning", "Global Label 'SPI_SCLK'"))
    r = FabErc().run(ctx_with(tmp_path, monkeypatch, rep))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["isolated_pin_label:Global Label 'SPI_SCLK'"]


def test_fab_erc_leaves_other_violations_to_sch_erc(tmp_path, monkeypatch):
    rep = report(("pin_not_connected", "error", "Symbol U1 Pin 3"))
    assert FabErc().run(ctx_with(tmp_path, monkeypatch, rep)).status == "pass"


def test_erc_gates_are_na_without_a_schematic(tmp_path):
    assert SchErc().run(Context(repo=tmp_path)).status == "na"
    assert FabErc().run(Context(repo=tmp_path)).status == "na"


def test_erc_gates_run_at_the_right_stages():
    assert SchErc.stages == frozenset({"sch", "layout", "fab"})
    assert FabErc.stages == frozenset({"fab"})


@pytest.mark.kicad
def test_sch_erc_runs_kicads_erc_on_a_real_schematic(tmp_path):
    r = SchErc().run(Context(repo=tmp_path, sch=FIX / "good.kicad_sch"))
    assert r.status in ("pass", "fail")
    assert "violation" in r.evidence
