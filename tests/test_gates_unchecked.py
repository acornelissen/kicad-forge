"""A gate that could not check is not a gate that passed.

"Does not apply" and "could not check" used to be one answer, n/a, and n/a
counted as shippable. With kicad-cli missing, nine gates went quiet and the
stage still printed SHIPPABLE; in an empty folder every gate was n/a and the
verdict was green. Now a gate whose tool or input failed refuses, and a
stage that checked nothing has no verdict to give.
"""

import pytest

from kforge import ForgeError
from kforge.cli import main
from kforge.gates import shippable
from kforge.gates.base import CheckResult, Context

PCB = (
    '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))'
    ' (footprint "R_0603" (layer "F.Cu") (at 5 5) (property "Reference" "R1")'
    ' (pad "1" smd rect (at 0 0) (size 1 1))))'
)
SCH = '(kicad_sch (version 20260306) (symbol (lib_id "Device:R") (property "Reference" "R1")))'


def _no_tool(*args, **kwargs):
    raise ForgeError("kicad-cli not found. Install KiCad or set KFORGE_KICAD_CLI.")


@pytest.fixture
def ctx(tmp_path, monkeypatch) -> Context:
    """A board and schematic on a machine where kicad-cli will not run."""
    from kforge.gates import base

    for name in ("drc_json", "erc_json", "netlist_from_sch"):
        monkeypatch.setattr(base, name, _no_tool)
    (tmp_path / "b.kicad_pcb").write_text(PCB)
    (tmp_path / "b.kicad_sch").write_text(SCH)
    return Context(
        repo=tmp_path, sch=tmp_path / "b.kicad_sch", pcb=tmp_path / "b.kicad_pcb"
    )


def _gate(gate_id):
    from kforge import gates

    return next(g for g in gates.all_gates() if g.id == gate_id)


@pytest.mark.parametrize(
    "gate_id",
    [
        "PCB-DRC",
        "PCB-DRC-OTHER",
        "PCB-SILK",
        "PCB-LIB",
        "PCB-PARITY",
        "SCH-ERC",
        "FAB-ERC",
        "SCH-NETCHECK",
    ],
)
def test_a_gate_whose_tool_will_not_run_refuses(ctx, gate_id):
    r = _gate(gate_id).run(ctx)
    assert r.status == "fail", r.evidence
    assert [f.key for f in r.findings] == ["unchecked"]
    assert "kicad-cli not found" in r.findings[0].detail
    assert r.evidence == "could not check"


def test_a_missing_tool_cannot_be_accepted_away(ctx):
    from kforge.gates.overrides import Override

    ctx.overrides = [
        Override(gate="PCB-DRC", key="unchecked", because="no kicad", date="2026-12-06")
    ]
    r = _gate("PCB-DRC").run(ctx)
    assert r.status == "fail" and not r.accepted


def test_a_golden_file_the_config_names_but_is_not_there_refuses(tmp_path):
    from kforge import gates

    (tmp_path / "b.kicad_sch").write_text(SCH)
    (tmp_path / "kforge.toml").write_text('[golden]\nfile = "golden.yaml"\n')
    ctx = Context(repo=tmp_path, sch=tmp_path / "b.kicad_sch")
    r = next(r for r in gates.run_stage(ctx, "sch") if r.gate_id == "SCH-GOLDEN")
    assert r.status == "fail"
    assert "golden.yaml is missing" in r.findings[0].detail


def _result(status) -> CheckResult:
    return CheckResult(gate_id="G", status=status, origin="", evidence="")


def test_a_stage_that_checked_nothing_is_not_shippable():
    assert not shippable([])
    assert not shippable([_result("na"), _result("na")])


def test_one_pass_and_no_fail_is_shippable():
    assert shippable([_result("pass"), _result("na")])
    assert not shippable([_result("pass"), _result("fail")])


def test_an_empty_folder_gets_no_verdict(tmp_path, capsys):
    assert main(["gate", "--stage", "sch", "--repo", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert "SHIPPABLE" not in captured.out
    assert "no schematic" in captured.err


@pytest.mark.parametrize("stage", ["layout", "fab"])
def test_a_board_stage_with_no_board_gets_no_verdict(tmp_path, capsys, stage):
    (tmp_path / "b.kicad_sch").write_text(SCH)
    assert main(["gate", "--stage", stage, "--repo", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert "SHIPPABLE" not in captured.out
    assert "no board" in captured.err


def test_the_verdict_names_the_gates_that_did_not_apply(tmp_path, capsys, monkeypatch):
    from kforge import gates
    from kforge.gates.base import na

    class Green:
        id, stages, origin = "GREEN", frozenset({"sch"}), ""

        def run(self, ctx):
            return CheckResult(gate_id="GREEN", status="pass", origin="", evidence="ok")

    class Skipped:
        stages, origin = frozenset({"sch"}), ""

        def __init__(self, gate_id):
            self.id = gate_id

        def run(self, ctx):
            return na(self, "not asked for")

    monkeypatch.setattr(
        gates, "all_gates", lambda: [Green(), Skipped("OPT-A"), Skipped("OPT-B")]
    )
    (tmp_path / "b.kicad_sch").write_text(SCH)
    assert main(["gate", "--stage", "sch", "--repo", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2] == "not applied (2): OPT-A, OPT-B"
    assert lines[-1] == "SHIPPABLE"


@pytest.mark.parametrize("stage", ["sch", "layout", "fab"])
def test_a_named_schematic_that_is_not_there_gets_no_verdict(tmp_path, capsys, stage):
    """kforge.toml names the schematic before it is drawn. The gates used to
    run anyway and report four of themselves as unable to check; the true
    answer is that there is nothing to gate yet."""
    (tmp_path / "kforge.toml").write_text(
        '[board]\nsch = "b.kicad_sch"\npcb = "b.kicad_pcb"\n'
    )
    (tmp_path / "b.kicad_pcb").write_text(PCB)
    assert main(["gate", "--stage", stage, "--repo", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert "could not check" not in captured.out and "SHIPPABLE" not in captured.out
    assert "schematic not found" in captured.err and "b.kicad_sch" in captured.err
    assert "kforge.toml" in captured.err and "kforge next" in captured.err
