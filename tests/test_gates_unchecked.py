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
        what = "a test stub"

        def run(self, ctx):
            return CheckResult(gate_id="GREEN", status="pass", origin="", evidence="ok")

    class Skipped:
        stages, origin = frozenset({"sch"}), ""
        what = "a test stub"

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


# --- the same run, for a program to read (--json)


def _fake_gates(monkeypatch):
    from kforge import gates
    from kforge.gates.base import Finding, finish, na

    class Green:
        id, stages, origin = "GREEN", frozenset({"sch"}), "why green exists"
        what = "a test stub"

        def run(self, ctx):
            return CheckResult(gate_id="GREEN", status="pass", origin="", evidence="ok")

    class Red:
        id, stages, origin = "RED", frozenset({"sch"}), "a board once shipped red"
        what = "a test stub"

        def run(self, ctx):
            found = [
                Finding(key="R1", detail="R1 is wrong"),
                Finding(key="R2", detail="so is R2"),
            ]
            return finish(self, ctx, found, "2 looked at")

    class Skipped:
        id, stages, origin = "OPT", frozenset({"sch"}), ""
        what = "a test stub"

        def run(self, ctx):
            return na(self, "not asked for")

    monkeypatch.setattr(gates, "all_gates", lambda: [Green(), Red(), Skipped()])


def test_gate_json_carries_everything_the_text_does(tmp_path, capsys, monkeypatch):
    """An agent or a CI job used to scrape lines like 'FAIL PCB-SILK'. The
    same run as one JSON document: every gate, its findings by key, what was
    accepted, what did not apply, and the verdict."""
    import json

    _fake_gates(monkeypatch)
    (tmp_path / "b.kicad_sch").write_text(SCH)
    (tmp_path / "kforge.overrides.toml").write_text(
        '[[override]]\ngate = "RED"\nkey = "R2"\nboard = "."\n'
        'because = "R2 is meant to be"\ndate = "2026-12-06"\n\n'
        '[[override]]\ngate = "RED"\nkey = "R9"\nboard = "."\n'
        'because = "long gone"\ndate = "2026-12-06"\n'
    )
    code = main(["gate", "--stage", "sch", "--repo", str(tmp_path), "--json"])
    out = json.loads(capsys.readouterr().out)  # nothing but the document

    assert code == 1 and out["shippable"] is False
    assert out["stage"] == "sch" and out["board"] == "."
    assert out["sch"] == "b.kicad_sch" and out["pcb"] is None
    by_id = {g["gate"]: g for g in out["gates"]}
    assert list(by_id) == ["GREEN", "RED", "OPT"]
    assert by_id["GREEN"] == {
        "gate": "GREEN", "status": "pass", "evidence": "ok", "origin": "",
        "findings": [], "accepted": [],
    }  # fmt: skip
    assert by_id["RED"]["status"] == "fail"
    assert by_id["RED"]["origin"] == "a board once shipped red"
    assert by_id["RED"]["findings"] == [{"key": "R1", "detail": "R1 is wrong"}]
    assert by_id["RED"]["accepted"] == [{"key": "R2", "detail": "so is R2"}]
    assert out["not_applied"] == ["OPT"]
    assert out["warnings"] == ["override RED=R9 for . matched nothing"]


def test_gate_json_exit_code_is_the_verdict(tmp_path, capsys, monkeypatch):
    import json

    from kforge import gates

    _fake_gates(monkeypatch)
    only_green = gates.all_gates()[:1]
    monkeypatch.setattr(gates, "all_gates", lambda: only_green)
    (tmp_path / "b.kicad_sch").write_text(SCH)
    assert main(["gate", "--stage", "sch", "--repo", str(tmp_path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["shippable"] is True


def test_gate_json_keeps_a_refusal_off_stdout(tmp_path, capsys):
    """Nothing to gate is an error, not a result: stdout stays empty so a
    reader never parses half a document."""
    assert main(["gate", "--stage", "sch", "--repo", str(tmp_path), "--json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == "" and "no schematic" in captured.err


# --- a failing run a person can read to the end


def _noisy(monkeypatch, count):
    from kforge import gates
    from kforge.gates.base import Finding, finish

    class Noisy:
        id, stages, origin = "NOISY", frozenset({"sch"}), "a ring too thin"
        what = "a test stub"

        def run(self, ctx):
            same = [Finding(key="annular", detail="ring is thin")] * 22
            each = [Finding(key=f"R{i}", detail=f"R{i} is wrong") for i in range(count)]
            return finish(self, ctx, same + each, "looked")

    monkeypatch.setattr(gates, "all_gates", lambda: [Noisy()])


def _gate_lines(tmp_path, capsys, *extra):
    (tmp_path / "b.kicad_sch").write_text(SCH)
    code = main(["gate", "--stage", "sch", "--repo", str(tmp_path), *extra])
    return code, capsys.readouterr().out.splitlines()


def test_the_same_finding_many_times_is_one_line_with_its_count(
    tmp_path, capsys, monkeypatch
):
    """One layout run printed 669 lines; a single finding was 22 of them,
    word for word."""
    _noisy(monkeypatch, 3)
    _, lines = _gate_lines(tmp_path, capsys)
    assert lines.count("        [annular] ring is thin (x22)") == 1
    assert not any(line.endswith("ring is thin") for line in lines)
    assert "        [R2] R2 is wrong" in lines


def test_a_long_list_is_cut_with_its_remainder_counted(tmp_path, capsys, monkeypatch):
    _noisy(monkeypatch, 40)
    _, lines = _gate_lines(tmp_path, capsys)
    shown = [line for line in lines if line.startswith("        [")]
    assert len(shown) == 20
    assert "        ... and 21 more finding(s); --all prints every one" in lines

    _, every = _gate_lines(tmp_path, capsys, "--all")
    assert len([line for line in every if line.startswith("        [")]) == 41
    assert not any("--all prints" in line for line in every)


def test_a_failing_run_ends_by_saying_what_failed_and_what_can_be_done(
    tmp_path, capsys, monkeypatch
):
    _noisy(monkeypatch, 1)
    code, lines = _gate_lines(tmp_path, capsys)
    assert code == 1
    assert lines[-3] == "1 gate(s) failed: NOISY"
    assert lines[-2] == (
        "fix each finding, or record why it stands: kforge gate --stage sch "
        '--accept GATE=KEY --because "why"'
    )
    assert lines[-1] == "NOT SHIPPABLE"


def _blind(monkeypatch, *, with_finding):
    """A gate that could not check, and optionally one with a finding."""
    from kforge import gates
    from kforge.gates.base import Finding, finish, unchecked

    class Blind:
        id, stages, origin = "BLIND", frozenset({"sch"}), "a tool that was not there"
        what = "a test stub"

        def run(self, ctx):
            return unchecked(self, "the tool would not run")

    class Wrong:
        id, stages, origin = "WRONG", frozenset({"sch"}), "a ring too thin"
        what = "a test stub"

        def run(self, ctx):
            return finish(
                self, ctx, [Finding(key="R1", detail="R1 is wrong")], "looked"
            )

    found = [Blind(), Wrong()] if with_finding else [Blind()]
    monkeypatch.setattr(gates, "all_gates", lambda: found)


def test_a_run_that_only_could_not_check_is_not_told_to_accept(
    tmp_path, capsys, monkeypatch
):
    """The closing line offered --accept GATE=KEY for a refusal, which no
    accept can settle: following it recorded an override that never applied."""
    _blind(monkeypatch, with_finding=False)
    code, lines = _gate_lines(tmp_path, capsys)
    assert code == 1
    assert lines[-3] == "1 gate(s) failed: BLIND"
    assert lines[-2] == (
        "could not check: BLIND. No accept settles that; its line above says "
        "what stopped it"
    )
    assert not any("--accept" in line for line in lines)
    assert lines[-1] == "NOT SHIPPABLE"


def test_a_run_with_a_finding_and_a_refusal_says_which_is_which(
    tmp_path, capsys, monkeypatch
):
    _blind(monkeypatch, with_finding=True)
    _, lines = _gate_lines(tmp_path, capsys)
    assert lines[-4] == "2 gate(s) failed: BLIND, WRONG"
    assert lines[-3] == (
        "fix each finding, or record why it stands: kforge gate --stage sch "
        '--accept GATE=KEY --because "why"'
    )
    assert lines[-2] == (
        "could not check: BLIND. No accept settles that; its line above says "
        "what stopped it"
    )


def test_a_gate_that_checked_some_and_not_all_says_so(tmp_path, capsys, monkeypatch):
    """SRC-LIVE reaches the catalogue for most parts and not for one. The
    part out of stock can be accepted; the one never checked cannot."""
    from kforge import gates
    from kforge.gates.base import Finding, finish

    class Partly:
        id, stages, origin = "PARTLY", frozenset({"sch"}), "a lookup that failed"
        what = "a test stub"

        def run(self, ctx):
            found = [
                Finding(key="C1", detail="C1: 0 in stock"),
                Finding(key="unchecked:C2", detail="C2: could not check stock"),
            ]
            return finish(self, ctx, found, "2 parts")

    monkeypatch.setattr(gates, "all_gates", lambda: [Partly()])
    _, lines = _gate_lines(tmp_path, capsys)
    assert lines[-4] == "1 gate(s) failed: PARTLY"
    assert lines[-3].startswith("fix each finding, or record why it stands")
    assert lines[-2] == (
        "could not check all of: PARTLY. No accept settles a finding keyed "
        "unchecked; its line above says what stopped it"
    )


def test_json_is_never_cut_or_grouped(tmp_path, capsys, monkeypatch):
    import json

    _noisy(monkeypatch, 40)
    (tmp_path / "b.kicad_sch").write_text(SCH)
    main(["gate", "--stage", "sch", "--repo", str(tmp_path), "--json"])
    (gate,) = json.loads(capsys.readouterr().out)["gates"]
    assert len(gate["findings"]) == 62
