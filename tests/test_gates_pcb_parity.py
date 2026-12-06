import pytest

from kforge.gates.base import Context
from kforge.gates.pcb_parity import PcbParity

MINI_PCB = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'


def _board(tmp_path):
    (tmp_path / "b.kicad_pcb").write_text(MINI_PCB)
    return tmp_path / "b.kicad_pcb"


def test_na_without_pcb(tmp_path):
    r = PcbParity().run(Context(repo=tmp_path))
    assert r.status == "na"


def test_passes_with_no_schematic_parity_data(tmp_path, monkeypatch):
    from kforge.gates import base

    monkeypatch.setattr(base, "drc_json", lambda pcb: {"schematic_parity": []})
    r = PcbParity().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "pass"


def test_flags_a_real_field_mismatch(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "schematic_parity": [
            {
                "type": "footprint_symbol_field_mismatch",
                "description": "Field 'Description' differs (PCB: '', Schematic: 'Unpolarized capacitor')",
                "items": [{"description": "Footprint C1"}],
                "severity": "warning",
            }
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbParity().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    assert r.findings[0].key.startswith("footprint_symbol_field_mismatch:C1:")


def test_a_mismatch_naming_no_part_is_keyed_by_its_fingerprint(tmp_path, monkeypatch):
    # It used to fall back to its position in KiCad's list, which moved when
    # an unrelated mismatch arrived.
    from kforge.gates import base

    report = {
        "schematic_parity": [
            {
                "type": "footprint_symbol_mismatch",
                "description": "some mismatch with no owner in the text",
                "items": [{"description": "unusual item shape"}],
            }
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbParity().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert r.status == "fail"
    kind, _, fingerprint = r.findings[0].key.partition(":")
    assert kind == "footprint_symbol_mismatch"
    assert len(fingerprint) == 8 and ":" not in fingerprint


def test_distinct_mismatches_same_ref_get_different_keys(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "schematic_parity": [
            {
                "type": "footprint_symbol_field_mismatch",
                "description": "Field 'Description' differs",
                "items": [{"description": "Footprint C1"}],
            },
            {
                "type": "footprint_symbol_field_mismatch",
                "description": "Field 'Value' differs",
                "items": [{"description": "Footprint C1"}],
            },
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbParity().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    keys = [f.key for f in r.findings]
    assert len(set(keys)) == 2


def test_flags_suspected_truncation_at_the_199_cap(tmp_path, monkeypatch):
    from kforge.gates import base

    report = {
        "schematic_parity": [
            {
                "type": "footprint_symbol_field_mismatch",
                "description": f"mismatch {i}",
                "items": [{"description": f"Footprint C{i}"}],
            }
            for i in range(199)
        ]
    }
    monkeypatch.setattr(base, "drc_json", lambda pcb: report)
    r = PcbParity().run(Context(repo=tmp_path, pcb=_board(tmp_path)))
    assert any(f.key == "truncated:footprint_symbol_field_mismatch" for f in r.findings)


@pytest.mark.icarus_corpus
@pytest.mark.kicad
def test_corpus_icarus_coupon_runs(icarus, tmp_path):
    pcb = icarus / "coupon-mono" / "coupon.kicad_pcb"
    sch = icarus / "coupon-mono" / "coupon.kicad_sch"
    r = PcbParity().run(Context(repo=tmp_path, pcb=pcb, sch=sch))
    assert r.status in ("pass", "fail")  # actively-developed board; just must complete
    assert r.evidence


# --- the parity test KiCad did not run

NOT_RUN = (
    "Failed to fetch schematic netlist for parity tests.\n"
    "Schematic parity tests require a fully annotated schematic.\n"
    "Found 0 violations\n"
)


def _ctx_with_report(tmp_path, report, with_schematic=True):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))')
    sch = tmp_path / "b.kicad_sch"
    if with_schematic:
        sch.write_text("(kicad_sch (version 20260306))")
    ctx = Context(repo=tmp_path, pcb=pcb, sch=sch if with_schematic else None)
    ctx._drc = report
    return ctx


def test_no_mismatches_is_not_a_pass_when_kicad_never_compared(tmp_path):
    """kicad-cli says it could not fetch the schematic's netlist, exits 0 and
    writes an empty schematic_parity list. Read as it stood, that was "0
    mismatches": a board checked against nothing passed."""
    report = {"schematic_parity": [], "parity_not_run": NOT_RUN.splitlines()[0]}
    r = PcbParity().run(_ctx_with_report(tmp_path, report))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["unchecked"]
    assert "Failed to fetch schematic netlist" in r.findings[0].detail


def test_a_board_with_no_schematic_at_all_has_nothing_to_compare(tmp_path):
    report = {"schematic_parity": [], "parity_not_run": NOT_RUN.splitlines()[0]}
    r = PcbParity().run(_ctx_with_report(tmp_path, report, with_schematic=False))
    assert r.status == "na" and "no schematic" in r.evidence


def test_a_comparison_that_ran_clean_still_passes(tmp_path):
    r = PcbParity().run(_ctx_with_report(tmp_path, {"schematic_parity": []}))
    assert r.status == "pass"


def test_the_drc_report_records_that_the_parity_test_did_not_run(tmp_path, monkeypatch):
    import subprocess

    from kforge import kicad

    def fake_run(args):
        out = args[args.index("-o") + 1]
        with open(out, "w") as f:
            f.write('{"schematic_parity": [], "violations": []}')
        return subprocess.CompletedProcess(args, 0, stdout=NOT_RUN, stderr="")

    monkeypatch.setattr(kicad, "_run", fake_run)
    report = kicad.drc_json(tmp_path / "b.kicad_pcb")
    assert (
        report["parity_not_run"]
        == "Failed to fetch schematic netlist for parity tests."
    )


def test_the_drc_report_is_silent_when_the_parity_test_ran(tmp_path, monkeypatch):
    import subprocess

    from kforge import kicad

    def fake_run(args):
        out = args[args.index("-o") + 1]
        with open(out, "w") as f:
            f.write('{"schematic_parity": []}')
        return subprocess.CompletedProcess(
            args, 0, stdout="Found 0 violations\n", stderr=""
        )

    monkeypatch.setattr(kicad, "_run", fake_run)
    assert "parity_not_run" not in kicad.drc_json(tmp_path / "b.kicad_pcb")
