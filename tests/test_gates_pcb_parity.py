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


# --- a board whose schematic carries another name ---------------------------
#
# KiCad's parity test only looks for <board>.kicad_sch beside the board. One
# circuit built into several boards (five lengths of one hinge flex) has no
# such file, so every one of them could not be checked, and a refusal cannot
# be accepted. The run is told which schematic it is, so it can stage the
# comparison itself.


def _variant(tmp_path):
    """flex-25.kicad_pcb beside flex.kicad_sch, which has one sub-sheet."""
    pcb = tmp_path / "flex-25.kicad_pcb"
    pcb.write_text(MINI_PCB)
    (tmp_path / "flex-25.kicad_pro").write_text('{"board": "25"}')
    (tmp_path / "flex.kicad_pro").write_text('{"board": "shared"}')
    sch = tmp_path / "flex.kicad_sch"
    sch.write_text('(kicad_sch (sheet (property "Sheetfile" "sub/tail.kicad_sch")))')
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "tail.kicad_sch").write_text("(kicad_sch tail)")
    return pcb, sch


def _staged_run(monkeypatch, said="Found 0 schematic parity issues\n", parity="[]"):
    """Stand in for kicad-cli, and record the folder it was run in."""
    import subprocess
    from pathlib import Path

    from kforge import kicad

    seen = {}

    def fake_run(args):
        board = Path(args[-1])
        seen["board"] = board.name
        seen["files"] = {
            str(p.relative_to(board.parent)): p.read_text()
            for p in sorted(board.parent.rglob("*"))
            if p.is_file()
        }
        Path(args[args.index("-o") + 1]).write_text(
            '{"violations": [{"type": "clearance"}], "schematic_parity": '
            + parity
            + "}"
        )
        return subprocess.CompletedProcess(args, 0, stdout=said, stderr="")

    monkeypatch.setattr(kicad, "_run", fake_run)
    return seen


def test_the_comparison_is_staged_under_the_boards_name(tmp_path, monkeypatch):
    from kforge import kicad

    pcb, sch = _variant(tmp_path)
    before = {p.name for p in tmp_path.iterdir()}
    seen = _staged_run(monkeypatch)
    report = kicad.parity_json(pcb, sch)

    assert seen["board"] == "flex-25.kicad_pcb"
    assert seen["files"] == {
        "flex-25.kicad_pcb": MINI_PCB,
        "flex-25.kicad_pro": '{"board": "25"}',  # the board's own project
        "flex-25.kicad_sch": sch.read_text(),  # the named schematic, renamed
        "sub/tail.kicad_sch": "(kicad_sch tail)",  # its sheets, where it expects them
    }
    assert report == {"schematic_parity": []}  # only what the comparison says
    assert {
        p.name for p in tmp_path.iterdir()
    } == before  # nothing written beside the board


def test_a_staged_comparison_that_did_not_run_says_so(tmp_path, monkeypatch):
    from kforge import kicad

    pcb, sch = _variant(tmp_path)
    _staged_run(monkeypatch, said=NOT_RUN)
    assert kicad.parity_json(pcb, sch)["parity_not_run"].startswith("Failed to fetch")


def test_a_board_without_its_own_project_takes_the_schematics(tmp_path, monkeypatch):
    from kforge import kicad

    pcb, sch = _variant(tmp_path)
    (tmp_path / "flex-25.kicad_pro").unlink()
    seen = _staged_run(monkeypatch)
    kicad.parity_json(pcb, sch)
    assert seen["files"]["flex-25.kicad_pro"] == '{"board": "shared"}'


@pytest.mark.parametrize(
    "sheetfile", ["../outside.kicad_sch", "/etc/outside.kicad_sch"]
)
def test_a_sheet_outside_the_schematics_folder_is_refused(
    tmp_path, monkeypatch, sheetfile
):
    """A schematic is a file someone else may have written. The staging copies
    what it names, so it copies nothing from outside the schematic's folder."""
    from kforge import ForgeError, kicad

    (tmp_path / "outside.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "board").mkdir()
    pcb, sch = _variant(tmp_path / "board")
    sch.write_text(f'(kicad_sch (sheet (property "Sheetfile" "{sheetfile}")))')
    _staged_run(monkeypatch)
    with pytest.raises(ForgeError, match="outside"):
        kicad.parity_json(pcb, sch)


def _gate_on_variant(tmp_path, monkeypatch, staged_report):
    from kforge.gates import pcb_parity

    pcb, sch = _variant(tmp_path)
    asked = []

    def fake(board, schematic):
        asked.append((board.name, schematic.name))
        return staged_report

    monkeypatch.setattr(pcb_parity, "parity_json", fake)
    ctx = Context(repo=tmp_path, pcb=pcb, sch=sch)
    # What KiCad says by itself: it found no flex-25.kicad_sch.
    ctx._drc = {"schematic_parity": [], "parity_not_run": NOT_RUN.splitlines()[0]}
    return PcbParity().run(ctx), asked


def test_a_board_is_compared_with_the_schematic_the_run_names(tmp_path, monkeypatch):
    r, asked = _gate_on_variant(tmp_path, monkeypatch, {"schematic_parity": []})
    assert asked == [("flex-25.kicad_pcb", "flex.kicad_sch")]
    assert r.status == "pass"
    assert "flex.kicad_sch" in r.evidence


def test_a_mismatch_against_the_named_schematic_is_a_finding(tmp_path, monkeypatch):
    mismatch = {
        "type": "footprint_symbol_mismatch",
        "description": "Value (P2) doesn't match symbol value (FPC 24 fingers)",
        "items": [{"description": "Footprint P2"}],
    }
    r, _ = _gate_on_variant(tmp_path, monkeypatch, {"schematic_parity": [mismatch]})
    assert r.status == "fail"
    assert [f.key.split(":")[:2] for f in r.findings] == [
        ["footprint_symbol_mismatch", "P2"]
    ]


def test_a_named_schematic_kicad_cannot_read_is_still_a_refusal(tmp_path, monkeypatch):
    not_run = {"schematic_parity": [], "parity_not_run": NOT_RUN.splitlines()[0]}
    r, _ = _gate_on_variant(tmp_path, monkeypatch, not_run)
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["unchecked"]
    assert "flex.kicad_sch" in r.findings[0].detail


def test_a_schematic_beside_the_board_under_its_name_is_not_staged(
    tmp_path, monkeypatch
):
    from kforge.gates import pcb_parity

    def never(board, schematic):
        raise AssertionError("staged a comparison KiCad can make by itself")

    monkeypatch.setattr(pcb_parity, "parity_json", never)
    r = PcbParity().run(_ctx_with_report(tmp_path, {"schematic_parity": []}))
    assert r.status == "pass"


@pytest.mark.kicad
def test_kicad_compares_a_board_with_a_schematic_of_another_name(tmp_path):
    """The whole chain against real kicad-cli, on the tutorial board saved
    under a second name: KiCad by itself finds no schematic for it, the
    staged comparison finds none wrong, and a value changed in the schematic
    is caught."""
    import shutil
    from pathlib import Path

    from kforge import kicad

    example = Path(__file__).resolve().parents[1] / "examples" / "qwiic-power"
    for name in ("qwiic-power.kicad_sch", "qwiic-power.kicad_pro"):
        shutil.copyfile(example / name, tmp_path / name)
    pcb = tmp_path / "qwiic-power-b.kicad_pcb"
    shutil.copyfile(example / "qwiic-power.kicad_pcb", pcb)
    sch = tmp_path / "qwiic-power.kicad_sch"

    assert "parity_not_run" in kicad.drc_json(pcb)
    # KiCad leaves a .kicad_prl beside a board it opens with no project of
    # its own; what matters is that the staged comparison adds nothing.
    before = sorted(p.name for p in tmp_path.iterdir())

    r = PcbParity().run(Context(repo=tmp_path, pcb=pcb, sch=sch))
    assert r.status == "pass", [f.detail for f in r.findings]
    assert r.evidence == "0 schematic-parity mismatch(es) against qwiic-power.kicad_sch"

    text = sch.read_text(encoding="utf-8")
    assert text.count('(property "Value" "RED"') == 1
    sch.write_text(
        text.replace('(property "Value" "RED"', '(property "Value" "GREEN"'),
        encoding="utf-8",
    )
    r = PcbParity().run(Context(repo=tmp_path, pcb=pcb, sch=sch))
    assert r.status == "fail"
    assert any("footprint_symbol_mismatch" in f.key for f in r.findings)
    assert sorted(p.name for p in tmp_path.iterdir()) == before
