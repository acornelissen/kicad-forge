import subprocess
import sys
from pathlib import Path

import pytest

from kforge import __version__
from kforge.cli import main
from tests.typing_helpers import must


def test_version_flag(capsys):
    assert main(["--version"]) == 0
    assert __version__ in capsys.readouterr().out


def test_version_names_kforge(capsys):
    main(["--version"])
    assert capsys.readouterr().out.startswith("kforge ")


def test_the_installed_entry_point_runs():
    script = "kforge"
    bin_dir = Path(sys.executable).parent
    out = subprocess.run(
        [str(bin_dir / script), "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.startswith("kforge ")


def test_console_script_runs():
    out = subprocess.run(
        [sys.executable, "-m", "kforge.cli", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0


def test_gate_stage_runs_and_reports(tmp_path, capsys, monkeypatch):
    from kforge import gates

    class Green:
        id = "GREEN"
        stages = frozenset({"sch"})
        origin = "test"

        def run(self, ctx):
            from kforge.gates.base import CheckResult

            return CheckResult("GREEN", "pass", "test", "all fine")

    monkeypatch.setattr(gates, "all_gates", lambda: [Green()])
    (tmp_path / "b.kicad_sch").write_text("(kicad_sch)")
    assert main(["gate", "--stage", "sch", "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "GREEN" in out and "SHIPPABLE" in out


def _schematic_first_repo(tmp_path):
    """A repo whose kforge.toml names a pcb nobody has created yet."""
    (tmp_path / "b.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "kforge.toml").write_text(
        '[board]\nsch = "b.kicad_sch"\npcb = "b.kicad_pcb"\n'
    )


def test_gate_sch_stage_treats_a_missing_configured_pcb_as_absent(
    tmp_path, capsys, monkeypatch
):
    from kforge import gates
    from kforge.gates.sch_parity import SchParity

    class Green:
        id, stages, origin = "GREEN", frozenset({"sch"}), "test"

        def run(self, ctx):
            from kforge.gates.base import CheckResult

            return CheckResult("GREEN", "pass", "test", "all fine")

    _schematic_first_repo(tmp_path)
    # SCH-PARITY alone is n/a here, and a stage that checked nothing has no
    # verdict, so a gate that does check runs beside it.
    monkeypatch.setattr(gates, "all_gates", lambda: [Green(), SchParity()])
    assert main(["gate", "--stage", "sch", "--repo", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "NA  SCH-PARITY" in out
    assert "b.kicad_pcb" in out  # says it looked for the pcb and did not find it


@pytest.mark.parametrize("stage", ["layout", "fab"])
def test_gate_layout_and_fab_refuse_a_missing_configured_pcb(tmp_path, capsys, stage):
    # Absent here would turn every pcb gate NA and print SHIPPABLE for a
    # board that does not exist - a kforge.toml typo must not pass a gate.
    _schematic_first_repo(tmp_path)
    assert main(["gate", "--stage", stage, "--repo", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert "b.kicad_pcb" in captured.err and "not found" in captured.err
    assert "SHIPPABLE" not in captured.out


def test_accept_requires_because(tmp_path):
    with pytest.raises(SystemExit):
        main(
            [
                "gate",
                "--stage",
                "fab",
                "--repo",
                str(tmp_path),
                "--accept",
                "FAB-LAND=R7",
            ]
        )


def test_discover_prefers_forge_toml(tmp_path):
    from kforge.cli.discover import discover

    (tmp_path / "a.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "b.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "kforge.toml").write_text('[board]\nsch = "a.kicad_sch"\n')
    sch, pcb = discover(tmp_path)
    assert sch is not None and sch.name == "a.kicad_sch" and pcb is None


def test_discover_ambiguous_raises(tmp_path):
    from kforge import ForgeError
    from kforge.cli.discover import discover

    (tmp_path / "a.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "b.kicad_sch").write_text("(kicad_sch)")
    with pytest.raises(ForgeError):
        discover(tmp_path)


def test_facts_coverage_reports_measured_and_missing(tmp_path, capsys):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "Package_TO_SOT_SMD:SOT-23-6" (layer "F.Cu") (at 10 10 0)\n'
        '    (property "Reference" "U2") (property "LCSC" "C58756")\n'
        '    (pad "1" smd rect (at -1.3 -0.95) (size 0.6 0.7)))\n'
        '  (footprint "Package_TO_SOT_SMD:SOT-23" (layer "F.Cu") (at 30 10 0)\n'
        '    (property "Reference" "Q9") (property "LCSC" "C55555")\n'
        '    (pad "1" smd rect (at -1 -0.95) (size 0.6 0.7))))\n'
    )
    rc = main(["facts", "coverage", "--pcb", str(pcb)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "1/2 parts have a measured rotation" in out
    assert "missing: Q9" in out


def test_bom_diff_reports_footprint_swap(tmp_path, capsys):
    pcb_a = tmp_path / "a.kicad_pcb"
    pcb_b = tmp_path / "b.kicad_pcb"
    pcb_a.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "Connector_THT:JST" (layer "F.Cu") (at 10 10 0)\n'
        '    (property "Reference" "J8")\n'
        '    (pad "1" thru_hole circle (at 0 0) (size 1 1) (drill 0.6))))\n'
    )
    pcb_b.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "Connector_SMD:JST" (layer "F.Cu") (at 10 10 0)\n'
        '    (property "Reference" "J8")\n'
        '    (pad "1" smd rect (at 0 0) (size 1 1))))\n'
    )
    rc = main(["bom", "diff", str(pcb_a), str(pcb_b)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "~ J8" in out and "footprint" in out


def test_bom_diff_clean_on_identical_boards(tmp_path, capsys):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))')
    rc = main(["bom", "diff", str(pcb), str(pcb)])
    assert rc == 0
    assert "no BOM differences" in capsys.readouterr().out


def test_doctor_reports_failing_checks(tmp_path, capsys, monkeypatch):
    from kforge import ForgeError
    from kforge.cli import doctor

    monkeypatch.setattr(
        doctor,
        "kicad_cli",
        lambda: (_ for _ in ()).throw(ForgeError("kicad-cli not found")),
    )
    rc = main(["doctor", str(tmp_path)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "board files" in out


def test_doctor_defaults_repo_to_cwd(tmp_path, capsys, monkeypatch):
    from kforge import ForgeError
    from kforge.cli import doctor

    monkeypatch.setattr(
        doctor,
        "kicad_cli",
        lambda: (_ for _ in ()).throw(ForgeError("kicad-cli not found")),
    )
    monkeypatch.chdir(tmp_path)
    rc = main(["doctor"])
    assert rc == 1


def test_facts_add_land_writes_and_reports(tmp_path, capsys, monkeypatch):
    from kforge import facts

    (tmp_path / "lands").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)

    rc = main(
        [
            "facts",
            "add-land",
            "XL-0201UWC",
            "--footprint",
            "LED-0201-datasheet",
            "--pad=-0.9,0,0.9,0.35",
            "--pad=0.9,0,0.9,0.35",
            "--source",
            "datasheet rev C fig 8",
            "--verified-on",
            "2026-08-14",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    # The path printed must be the file that exists, not a hardcoded relative
    # one: once kforge is installed rather than run from a checkout, a
    # "kforge/facts/..." string names nothing the reader can go and look at.
    written = tmp_path / "lands" / "XL-0201UWC__LED-0201-datasheet.toml"
    assert f"wrote {written} (kforge's own store)" in out
    assert written.is_file()
    loaded = facts.load_lands()[("XL-0201UWC", "LED-0201-datasheet")]
    assert loaded.pad_count == 2
    assert loaded.source == "datasheet rev C fig 8"


def test_facts_written_upstream_say_what_that_means(tmp_path, capsys, monkeypatch):
    """ICARUS split six facts into kforge's own store and one into their board
    repo by accident, because they had changed directory for an unrelated
    reason. The line saying where it went has to be worth reading."""
    from kforge import facts

    monkeypatch.setattr(facts, "_root", lambda: tmp_path)

    rc = main(
        [
            "facts",
            "add-rotation",
            "C12345",
            "--repo",
            str(tmp_path),  # not a board repo: no kforge.toml, no kforge.facts/
            "--rotation",
            "270",
            "--measured-by",
            "derive_cpl_rotations.py",
            "--residual",
            "0.012",
            "--footprint",
            "Package_TO_SOT_SMD:SOT-23-6",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "kforge's own store" in out
    assert "every board" in out
    assert "--repo" in out


def test_facts_written_to_a_board_repo_dont_carry_the_warning(tmp_path, capsys):
    (tmp_path / "kforge.toml").write_text("")
    rc = main(
        [
            "facts",
            "add-rotation",
            "C12345",
            "--repo",
            str(tmp_path),
            "--rotation",
            "270",
            "--measured-by",
            "derive_cpl_rotations.py",
            "--residual",
            "0.012",
            "--footprint",
            "Package_TO_SOT_SMD:SOT-23-6",
        ]
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "(this repo)" in out
    assert "every board" not in out


def test_facts_add_land_rejects_malformed_pad(tmp_path, capsys):
    rc = main(
        [
            "facts",
            "add-land",
            "C1",
            "--footprint",
            "R_0402",
            "--pad",
            "not,enough",
            "--source",
            "x",
        ]
    )
    assert rc == 2
    assert "error:" in capsys.readouterr().err


def test_facts_generate_land_writes_when_clean(tmp_path, capsys, monkeypatch):
    from kforge import facts

    (tmp_path / "lands").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)

    # Real ICARUS numbers (XL-0201UWC, C965789): IPC-7351B nominal land,
    # real 1.4mm pitch, a real outer fillet past the 0.65x0.35mm body.
    rc = main(
        [
            "facts",
            "generate-land",
            "XL-0201UWC",
            "--footprint",
            "LED-0201-datasheet",
            "--pad-w",
            "0.30",
            "--pad-h",
            "0.35",
            "--pad-dx",
            "0.30",
            "--body-x",
            "0.65",
            "--body-y",
            "0.35",
            "--fillet",
            "out",
            "--pitch",
            "1.4",
            "--source",
            "datasheet rev C fig 8",
            "--verified-on",
            "2026-08-15",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert f"wrote {tmp_path / 'lands' / 'XL-0201UWC__LED-0201-datasheet.toml'}" in out
    loaded = facts.load_lands()[("XL-0201UWC", "LED-0201-datasheet")]
    assert loaded.pad_count == 2
    assert loaded.pads == ((-0.3, 0.0, 0.3, 0.35), (0.3, 0.0, 0.3, 0.35))


def test_facts_generate_land_refuses_to_write_on_collision(
    tmp_path, capsys, monkeypatch
):
    from kforge import facts

    (tmp_path / "lands").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)

    rc = main(
        [
            "facts",
            "generate-land",
            "C1",
            "--footprint",
            "LED-0201-ipc",
            "--pad-w",
            "0.30",
            "--pad-h",
            "0.35",
            "--pad-dx",
            "0.30",
            "--body-x",
            "0.65",
            "--body-y",
            "0.35",
            "--fillet",
            "out",
            "--pitch",
            "0.80",
            "--source",
            "test",
        ]
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert "COLLIDES" in out
    assert facts.load_lands() == {}


def test_decisions_lint_clean_file(tmp_path, capsys):
    md = tmp_path / "decisions.md"
    md.write_text(
        "# Decisions\n\n## Display\n\n"
        "| # | Decision | Reasoning |\n|---|---|---|\n| 1 | X | Y |\n"
    )
    rc = main(["decisions", "lint", str(md)])
    assert rc == 0
    assert "clean: 1 decisions" in capsys.readouterr().out


def test_decisions_lint_flags_gap_and_open_item(tmp_path, capsys):
    md = tmp_path / "decisions.md"
    md.write_text(
        "# Decisions\n\n## Display\n\n"
        "| # | Decision | Reasoning |\n|---|---|---|\n| 2 | X | Y |\n\n"
        "## Open\n\n- **No location cue at all.**\n"
    )
    rc = main(["decisions", "lint", str(md)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "expected #1, found #2" in out
    assert "names no answer location" in out


def test_ampacity_check_survives_fault(tmp_path, capsys):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035))))\n'
        '  (footprint "X" (layer "F.Cu") (at 0 0)\n'
        '    (property "Reference" "J1")\n'
        '    (pad "1" smd rect (at 0 0) (size 0.6 0.6) (net "+12V")))\n'
        "  (segment (start 0 0) (end 20 0) (width 2.0)\n"
        '    (layer "F.Cu") (net "+12V")))\n'
    )
    rc = main(
        [
            "ampacity",
            "check",
            "--pcb",
            str(pcb),
            "--net",
            "+12V",
            "--source",
            "J1",
            "--steady",
            "0.01",
            "--fault",
            "0.02",
            "--r-max",
            "5",
            "--samples",
            "90",
            "--r-step",
            "0.5",
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "survives fault current" in out


def test_ampacity_check_missing_pcb_errors(tmp_path, capsys):
    rc = main(
        [
            "ampacity",
            "check",
            "--repo",
            str(tmp_path),
            "--net",
            "+12V",
            "--source",
            "J1",
            "--steady",
            "1",
            "--fault",
            "2",
        ]
    )
    assert rc == 2


_ROTATION_PADS = [
    ("1", -1.0, -0.5),
    ("2", 0.0, -0.5),
    ("3", 1.0, -0.5),
    ("4", 1.0, 0.5),
    ("5", 0.0, 0.5),
    ("6", -1.0, 0.5),
]


def _rotation_pcb_text(pads=_ROTATION_PADS):
    pad_lines = "\n".join(
        f'    (pad "{n}" smd rect (at {x} {y}) (size 0.4 0.6))' for n, x, y in pads
    )
    return (
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "X" (layer "F.Cu") (at 10 20 0)\n'
        '    (property "Reference" "U2") (property "LCSC" "C205990")\n'
        f"{pad_lines}))\n"
    )


def _rotation_fetch(pads=_ROTATION_PADS):
    """A fake EasyEDA fetch whose parsed pads exactly match the KiCad
    layout above - the "no correction needed" case (correction_deg=0)."""
    import json

    def fetch(url: str) -> str:
        shape = [
            f"PAD~ELLIPSE~{x / 0.254}~{y / 0.254}~i~i~i~i~{n}~i" for n, x, y in pads
        ]
        return json.dumps(
            {
                "success": True,
                "result": {"packageDetail": {"dataStr": {"shape": shape}}},
            }
        )

    return fetch


def test_facts_verify_rotation_no_existing_fact(tmp_path, capsys, monkeypatch):
    from kforge import facts
    from kforge.source import easyeda

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_rotation_pcb_text())
    monkeypatch.setattr(easyeda, "_curl_fetch", _rotation_fetch())

    rc = main(["facts", "verify-rotation", "U2", "--pcb", str(pcb)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "measured rotation 0" in out
    assert "no recorded fact yet" in out


def test_facts_verify_rotation_disagrees_with_existing_fact(
    tmp_path, capsys, monkeypatch
):
    from kforge import facts
    from kforge.source import easyeda

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    facts.write_rotation_fact(
        lcsc="C205990",
        rotation=180,
        measured_by="test",
        residual_mm=0.01,
        footprint="X",
        verified_on="2026-01-01",
    )

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_rotation_pcb_text())
    monkeypatch.setattr(easyeda, "_curl_fetch", _rotation_fetch())

    rc = main(["facts", "verify-rotation", "U2", "--pcb", str(pcb)])
    assert rc == 1
    out = capsys.readouterr().out
    assert "DISAGREES with recorded fact (180)" in out


def test_facts_verify_rotation_agrees_with_existing_fact(tmp_path, capsys, monkeypatch):
    from kforge import facts
    from kforge.source import easyeda

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    facts.write_rotation_fact(
        lcsc="C205990",
        rotation=0,
        measured_by="test",
        residual_mm=0.01,
        footprint="X",
        verified_on="2026-01-01",
    )

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_rotation_pcb_text())
    monkeypatch.setattr(easyeda, "_curl_fetch", _rotation_fetch())

    rc = main(["facts", "verify-rotation", "U2", "--pcb", str(pcb)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "OK - agrees with recorded fact (0)" in out


def test_verify_rotation_does_not_call_another_land_s_fact_a_disagreement(
    tmp_path, capsys, monkeypatch
):
    """C189624: 270 on KiCad's stock LGA-12, 0 on a footprint made from
    EasyEDA's drawing. Measuring the second is a new fact, not a correction
    to the first."""
    from kforge import facts
    from kforge.source import easyeda

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    facts.write_rotation_fact(
        lcsc="C205990",
        rotation=180,
        measured_by="test",
        residual_mm=0.01,
        footprint="Package_LGA:Stock_LGA-12",
        verified_on="2026-01-01",
    )
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_rotation_pcb_text())
    monkeypatch.setattr(easyeda, "_curl_fetch", _rotation_fetch())

    rc = main(["facts", "verify-rotation", "U2", "--pcb", str(pcb)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "DISAGREES" not in out and "--contradicts" not in out
    assert "measured on Package_LGA:Stock_LGA-12" in out
    assert "kforge facts verify-rotation U2 --record" in out


def test_verify_rotation_record_writes_the_fact_it_measured(
    tmp_path, capsys, monkeypatch
):
    """The measurement used to be printed as a line to paste into
    add-rotation. A fact now also holds where every pad sits, which no one
    should paste: --record writes what was measured, in one step."""
    from kforge import facts
    from kforge.facts import load_rotations
    from kforge.source import easyeda

    (tmp_path / "kforge.toml").write_text("")
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_rotation_pcb_text())
    monkeypatch.setattr(easyeda, "_curl_fetch", _rotation_fetch())
    shipped = tmp_path / "shipped"
    (shipped / "rotations").mkdir(parents=True)
    monkeypatch.setattr(facts, "_root", lambda: shipped)

    args = [
        "facts",
        "verify-rotation",
        "U2",
        "--pcb",
        str(pcb),
        "--repo",
        str(tmp_path),
    ]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "kforge facts verify-rotation U2 --record" in out
    assert not (tmp_path / "kforge.facts").exists()  # measuring writes nothing

    assert main([*args, "--record", "--note", "pin 1 is top left"]) == 0
    out = capsys.readouterr().out
    assert "wrote" in out and "C205990__X.toml" in out and "(this repo)" in out
    fact = must(load_rotations(tmp_path).on("C205990", "X"))
    assert (fact.rotation, fact.footprint, fact.note) == (0, "X", "pin 1 is top left")
    assert fact.measured_by == "kforge facts verify-rotation"
    assert (fact.origin_dx_mm, fact.origin_dy_mm) == (0.0, 0.0)
    # Every pad, by number, where it sits in the footprint with y up.
    assert sorted(fact.pads) == sorted((n, x, -y) for n, x, y in _ROTATION_PADS)

    # Run again, it agrees with what it wrote.
    assert main(args) == 0
    assert "OK - agrees with recorded fact (0)" in capsys.readouterr().out


# KiCad's SOT-23-3 rows at +-1.05 mm, EasyEDA's at +-1.14: both centred on
# the body, but two pads on one side pull the pads' average by 0.03 mm.
_SOT23_3_KICAD_FILE = [("1", -1.05, -0.95), ("2", -1.05, 0.95), ("3", 1.05, 0.0)]
_SOT23_3_EASYEDA = [("1", -1.14, -0.95), ("2", -1.14, 0.95), ("3", 1.14, 0.0)]


def test_verify_rotation_will_not_record_an_origin_its_two_estimates_dispute(
    tmp_path, capsys, monkeypatch
):
    """The pads' average and the midpoint of their extent put EasyEDA's
    origin 0.03 mm apart. Neither is known right, so --record refuses until
    the origin is given by hand, and then writes that one."""
    from kforge import facts
    from kforge.facts import load_rotations
    from kforge.source import easyeda

    (tmp_path / "kforge.toml").write_text("")
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_rotation_pcb_text(_SOT23_3_KICAD_FILE))
    monkeypatch.setattr(easyeda, "_curl_fetch", _rotation_fetch(_SOT23_3_EASYEDA))
    shipped = tmp_path / "shipped"
    (shipped / "rotations").mkdir(parents=True)
    monkeypatch.setattr(facts, "_root", lambda: shipped)
    args = [
        "facts",
        "verify-rotation",
        "U2",
        "--pcb",
        str(pcb),
        "--repo",
        str(tmp_path),
    ]

    assert main(args) == 0
    out = capsys.readouterr().out
    assert "(0.030, 0.000)" in out and "(0.000, 0.000)" in out
    assert "--origin" in out

    assert main([*args, "--record"]) == 2
    assert "--origin" in capsys.readouterr().out
    assert load_rotations(tmp_path).on("C205990", "X") is None

    assert main([*args, "--record", "--origin", "0,0"]) == 0
    fact = must(load_rotations(tmp_path).on("C205990", "X"))
    assert (fact.origin_dx_mm, fact.origin_dy_mm) == (0.0, 0.0)


def test_verify_rotation_record_says_what_it_replaces(tmp_path, capsys, monkeypatch):
    from kforge import facts
    from kforge.facts import load_rotations
    from kforge.source import easyeda

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    facts.write_rotation_fact(
        "C205990", 180, "test", 0.01, "X", verified_on="2026-01-01"
    )
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_rotation_pcb_text())
    monkeypatch.setattr(easyeda, "_curl_fetch", _rotation_fetch())

    rc = main(["facts", "verify-rotation", "U2", "--pcb", str(pcb), "--record"])
    assert rc == 0
    assert "DISAGREES with recorded fact (180)" in capsys.readouterr().out
    fact = must(load_rotations().on("C205990", "X"))
    assert fact.rotation == 0 and fact.contradicts == "previous fact: 180"


def test_verify_rotation_records_nothing_it_could_not_measure(
    tmp_path, capsys, monkeypatch
):
    from kforge import facts
    from kforge.source import easyeda

    (tmp_path / "rotations").mkdir()
    monkeypatch.setattr(facts, "_root", lambda: tmp_path)
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(_rotation_pcb_text())
    other = [(n, x * 3, y * 3) for n, x, y in _ROTATION_PADS]  # not this part
    monkeypatch.setattr(easyeda, "_curl_fetch", _rotation_fetch(other))

    rc = main(["facts", "verify-rotation", "U2", "--pcb", str(pcb), "--record"])
    assert rc == 2 and "INCONCLUSIVE" in capsys.readouterr().out
    assert list((tmp_path / "rotations").iterdir()) == []


def test_add_rotation_refuses_a_fact_that_names_no_footprint(tmp_path, capsys):
    (tmp_path / "kforge.toml").write_text("")
    with pytest.raises(SystemExit):
        main(
            ["facts", "add-rotation", "C12345", "--repo", str(tmp_path),
             "--rotation", "270", "--measured-by", "test", "--residual", "0.012"]
        )  # fmt: skip
    assert "--footprint" in capsys.readouterr().err
    assert list(tmp_path.rglob("C12345.toml")) == []


def test_facts_verify_rotation_names_other_lands_sharing_lcsc(
    tmp_path, capsys, monkeypatch
):
    """Same shape as the ICARUS coupon's C965789: one LCSC, two lands. The
    residual is meaningless without knowing which one it's for."""
    from kforge.source import easyeda

    pad_lines = "\n".join(
        f'    (pad "{n}" smd rect (at {x} {y}) (size 0.4 0.6))'
        for n, x, y in _ROTATION_PADS
    )
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))\n'
        '  (footprint "coupon:LED-0201-ipc" (layer "F.Cu") (at 10 20 0)\n'
        '    (property "Reference" "D1") (property "LCSC" "C965789")\n'
        f"{pad_lines})\n"
        '  (footprint "coupon:LED-0201-datasheet" (layer "F.Cu") (at 30 20 0)\n'
        '    (property "Reference" "D1001") (property "LCSC" "C965789")\n'
        f"{pad_lines}))\n"
    )
    monkeypatch.setattr(easyeda, "_curl_fetch", _rotation_fetch())

    rc = main(["facts", "verify-rotation", "D1", "--pcb", str(pcb)])
    assert rc == 0
    out = capsys.readouterr().out
    assert (
        "C965789 also sits on coupon:LED-0201-datasheet (1 part); "
        "this residual is for coupon:LED-0201-ipc" in out
    )


def test_main_catches_forge_error_cleanly(tmp_path, capsys):
    """An ambiguous-schematic ForgeError from discover() must not crash
    main() with a raw traceback: kforge gate against a repo with two
    .kicad_sch files should print a clean error and exit 2."""
    (tmp_path / "a.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "b.kicad_sch").write_text("(kicad_sch)")
    rc = main(["gate", "--stage", "sch", "--repo", str(tmp_path)])
    assert rc == 2
    err = capsys.readouterr().err
    assert "error:" in err
    assert "kicad_sch" in err


def test_gate_exception_becomes_fail_result_other_gates_still_run(
    tmp_path, capsys, monkeypatch
):
    """A gate that raises ForgeError inside run_stage/_cmd_gate must not
    abort the whole stage: it becomes a fail result for that gate alone,
    the other gates still run, and a SHIPPABLE/NOT SHIPPABLE line still
    prints."""
    from kforge import ForgeError, gates
    from kforge.gates.base import CheckResult

    class Explodes:
        id = "EXPLODES"
        stages = frozenset({"sch"})
        origin = "test"

        def run(self, ctx):
            raise ForgeError("kaboom")

    class Green:
        id = "GREEN"
        stages = frozenset({"sch"})
        origin = "test"

        def run(self, ctx):
            return CheckResult("GREEN", "pass", "test", "all fine")

    monkeypatch.setattr(gates, "all_gates", lambda: [Explodes(), Green()])
    (tmp_path / "b.kicad_sch").write_text("(kicad_sch)")
    rc = main(["gate", "--stage", "sch", "--repo", str(tmp_path)])
    out = capsys.readouterr().out
    assert "EXPLODES" in out
    assert "kaboom" in out
    assert "GREEN" in out
    assert "NOT SHIPPABLE" in out
    assert rc == 1


def test_a_given_schematic_is_not_searched_for(tmp_path, capsys):
    """A repo with one KiCad project per directory has several schematics.
    Naming one with --sch must be enough: discovery used to run anyway and
    refuse the repo as ambiguous, even for the file it had just been given."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "a.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "b" / "b.kicad_sch").write_text("(kicad_sch)")
    main(
        [
            "gate",
            "--stage",
            "sch",
            "--repo",
            str(tmp_path),
            "--sch",
            str(tmp_path / "a" / "a.kicad_sch"),
        ]
    )
    assert "error:" not in capsys.readouterr().err


def test_the_pcb_is_the_one_beside_the_given_schematic(tmp_path):
    """With several boards in one repo, a repo-wide PCB search would pick the
    wrong one. The board that goes with a schematic sits next to it."""
    from kforge.cli.discover import resolve

    for board in ("main", "half-b"):
        (tmp_path / board).mkdir()
        (tmp_path / board / f"{board}.kicad_sch").write_text("(kicad_sch)")
        (tmp_path / board / f"{board}.kicad_pcb").write_text("(kicad_pcb)")
    sch = tmp_path / "main" / "main.kicad_sch"
    assert resolve(tmp_path, sch, None) == (sch, tmp_path / "main" / "main.kicad_pcb")


def test_a_given_schematic_with_no_pcb_beside_it_has_no_pcb(tmp_path):
    from kforge.cli.discover import resolve

    (tmp_path / "main").mkdir()
    sch = tmp_path / "main" / "main.kicad_sch"
    sch.write_text("(kicad_sch)")
    (tmp_path / "other.kicad_pcb").write_text("(kicad_pcb)")
    assert resolve(tmp_path, sch, None) == (sch, None)


def _split_pair(repo, draw_sch=True):
    """A board whose schematic and pcb kforge.toml names in two folders."""
    (repo / "schematic").mkdir()
    (repo / "layout").mkdir()
    if draw_sch:
        (repo / "schematic" / "main.kicad_sch").write_text("(kicad_sch)")
    (repo / "layout" / "main.kicad_pcb").write_text("(kicad_pcb)")
    (repo / "kforge.toml").write_text(
        '[board]\nsch = "schematic/main.kicad_sch"\npcb = "layout/main.kicad_pcb"\n'
    )
    return repo / "schematic" / "main.kicad_sch", repo / "layout" / "main.kicad_pcb"


def test_a_given_pcb_takes_the_schematic_the_config_pairs_it_with(tmp_path):
    """The schematic was looked for beside the board alone, so a pair that
    kforge.toml names in two folders lost its schematic."""
    from kforge.cli.discover import resolve

    sch, pcb = _split_pair(tmp_path)
    assert resolve(tmp_path, None, pcb) == (sch, pcb)
    assert resolve(tmp_path, sch, None) == (sch, pcb)


def test_a_pair_given_relative_to_the_repo_is_the_configured_one(tmp_path, monkeypatch):
    from kforge.cli.discover import resolve

    sch, _ = _split_pair(tmp_path)
    monkeypatch.chdir(tmp_path)
    given = Path("layout/main.kicad_pcb")
    assert resolve(tmp_path, None, given) == (sch, given)


def test_a_gate_on_a_pcb_whose_named_schematic_is_missing_refuses(
    tmp_path, monkeypatch, capsys
):
    """kforge.toml names the schematic and it is not there. A gate given the
    pcb alone ran with no schematic, so the fab stage could pass a board
    that was never checked against one."""
    from kforge import gates

    monkeypatch.setattr(gates, "all_gates", list)
    _split_pair(tmp_path, draw_sch=False)
    rc = main(
        ["gate", "--stage", "fab", "--repo", str(tmp_path),
         "--pcb", "layout/main.kicad_pcb"]
    )  # fmt: skip
    assert rc == 2
    assert "schematic not found" in capsys.readouterr().err


def test_accept_records_every_override_given(tmp_path, monkeypatch):
    """argparse kept only the last --accept: 14 given, 1 recorded, and each
    of the other 13 cost a full gate run to record one at a time."""
    from kforge import gates
    from kforge.gates.overrides import load_overrides

    monkeypatch.setattr(gates, "all_gates", list)
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    args = ["gate", "--stage", "fab", "--repo", str(tmp_path), "--because", "why"]
    for key in ("a", "b", "c"):
        args += ["--accept", f"PCB-DRC={key}"]
    main(args)
    assert [(o.gate, o.key, o.because) for o in load_overrides(tmp_path)] == [
        ("PCB-DRC", "a", "why"),
        ("PCB-DRC", "b", "why"),
        ("PCB-DRC", "c", "why"),
    ]


def test_a_malformed_accept_records_nothing(tmp_path, monkeypatch):
    """Every --accept is checked before any is written, so a typo in the
    last one does not leave the first ones recorded and the run half-done."""
    from kforge import gates
    from kforge.gates.overrides import load_overrides

    monkeypatch.setattr(gates, "all_gates", list)
    args = ["gate", "--stage", "fab", "--repo", str(tmp_path), "--because", "why",
            "--accept", "PCB-DRC=a", "--accept", "PCB-DRC"]  # fmt: skip
    assert main(args) == 2
    assert load_overrides(tmp_path) == []


@pytest.mark.parametrize("key", ["unchecked", "error", "unchecked:C404"])
def test_a_refusal_cannot_be_accepted(tmp_path, capsys, monkeypatch, key):
    """A gate that could not check takes no override, by design. --accept
    still wrote one for it, said nothing, and the gate went on failing: an
    entry that was dead the moment it was recorded."""
    from kforge import gates
    from kforge.gates.overrides import load_overrides

    monkeypatch.setattr(gates, "all_gates", list)
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    args = ["gate", "--stage", "layout", "--repo", str(tmp_path), "--because", "why",
            "--accept", "PCB-DRC=a", "--accept", f"PCB-PARITY={key}"]  # fmt: skip
    assert main(args) == 2
    assert load_overrides(tmp_path) == []
    err = capsys.readouterr().err
    assert f"PCB-PARITY={key}" in err
    assert "could not" in err and "cannot be accepted" in err


def test_gate_warns_of_a_dead_override_without_failing(tmp_path, capsys, monkeypatch):
    from kforge import gates
    from kforge.gates.base import CheckResult
    from kforge.gates.overrides import record_override

    class Clean:
        id = "GREEN"
        stages = frozenset({"sch"})
        origin = "test"

        def run(self, ctx):
            return CheckResult("GREEN", "pass", "test", "all fine")

    board = tmp_path / "main"
    board.mkdir()
    (board / "main.kicad_sch").write_text("(kicad_sch)")
    record_override(tmp_path, "GREEN", "gone", "was real once", board="main")
    monkeypatch.setattr(gates, "all_gates", lambda: [Clean()])
    args = ["gate", "--stage", "sch", "--repo", str(tmp_path)]
    assert main([*args, "--sch", str(board / "main.kicad_sch")]) == 0
    out = capsys.readouterr().out
    assert "WARN  override GREEN=gone for main matched nothing" in out
    assert "SHIPPABLE" in out


def test_gate_warns_of_a_fact_still_named_for_its_lcsc_number(
    tmp_path, capsys, monkeypatch
):
    """A repo fact from before the re-key is read, and the run says how to
    move it, as it says an override matched nothing."""
    import json

    from kforge import gates
    from kforge.gates.base import CheckResult

    class Clean:
        id = "GREEN"
        stages = frozenset({"sch"})
        origin = "test"

        def run(self, ctx):
            return CheckResult("GREEN", "pass", "test", "all fine")

    board = tmp_path / "main"
    board.mkdir()
    (board / "main.kicad_sch").write_text("(kicad_sch)")
    bodies = tmp_path / "kforge.facts" / "bodies"
    bodies.mkdir(parents=True)
    (bodies / "C2072359.toml").write_text(
        'lcsc = "C2072359"\nmpn = "TPS610997YFFR"\nheight_above_mm = 0.6\n'
        'source = "p.31"\nverified_on = "2026-12-11"\n'
    )
    monkeypatch.setattr(gates, "all_gates", lambda: [Clean()])
    args = ["gate", "--stage", "sch", "--repo", str(tmp_path)]
    args += ["--sch", str(board / "main.kicad_sch")]
    assert main(args) == 0
    out = capsys.readouterr().out
    assert "WARN  kforge.facts/bodies/C2072359.toml is named for its LCSC" in out
    assert "rename it TI__TPS610997YFFR.toml" in out
    assert main([*args, "--json"]) == 0
    (warning,) = json.loads(capsys.readouterr().out)["warnings"]
    assert warning.startswith("kforge.facts/bodies/C2072359.toml")


# --- paths given on the command line


def _one_green_gate(monkeypatch):
    from kforge import gates
    from kforge.gates.base import CheckResult

    class Green:
        id, stages, origin = "GREEN", frozenset({"sch", "layout", "fab"}), "test"

        def run(self, ctx):
            return CheckResult("GREEN", "pass", "test", f"sch={ctx.sch} pcb={ctx.pcb}")

    monkeypatch.setattr(gates, "all_gates", lambda: [Green()])


def test_a_schematic_path_that_does_not_exist_is_one_line_not_a_traceback(
    tmp_path, capsys, monkeypatch
):
    _one_green_gate(monkeypatch)
    code = main(
        [
            "gate",
            "--stage",
            "sch",
            "--repo",
            str(tmp_path),
            "--sch",
            "no/such.kicad_sch",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "schematic not found: no/such.kicad_sch" in captured.err
    assert "SHIPPABLE" not in captured.out


def test_a_relative_path_is_also_looked_for_under_the_repo(
    tmp_path, capsys, monkeypatch
):
    """Run from another folder with --repo, a path relative to the repo is
    the natural thing to type."""
    _one_green_gate(monkeypatch)
    (tmp_path / "hw").mkdir()
    (tmp_path / "hw" / "b.kicad_sch").write_text("(kicad_sch)")
    (tmp_path / "hw" / "b.kicad_pcb").write_text("(kicad_pcb)")
    monkeypatch.chdir(tmp_path.parent)
    code = main(
        ["gate", "--stage", "layout", "--repo", str(tmp_path),
         "--sch", "hw/b.kicad_sch", "--pcb", "hw/b.kicad_pcb"]
    )  # fmt: skip
    out = capsys.readouterr().out
    assert code == 0
    assert str(tmp_path / "hw" / "b.kicad_sch") in out
    assert str(tmp_path / "hw" / "b.kicad_pcb") in out


def test_accepted_overrides_name_a_repeated_key_once():
    """KiCad can report two identical violations (two silk segments of one
    connector clipped by the same edge). They share a key, one override
    accepts both, and the accepted line names that key once with its count,
    as the findings lines do. It used to print the key twice."""
    from kforge.cli import _accepted_line
    from kforge.gates.base import Finding

    key = "silk_edge_clearance:J1:8a23cd86"
    accepted = [Finding(key=key, detail="clipped"), Finding(key=key, detail="clipped")]
    accepted.append(Finding(key="overhang:J1", detail="overhang"))

    assert _accepted_line(accepted) == (f"accepted overrides: {key} (x2), overhang:J1")
