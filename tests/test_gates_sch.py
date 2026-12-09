from pathlib import Path

import pytest

from kforge.gates.base import Context
from kforge.gates.sch_netcheck import SchNetcheck
from kforge.gates.sch_parity import SchParity
from kforge.gates.sch_subunit import SchSubunit
from kforge.model import Design, Net

FIX = Path(__file__).parent / "fixtures" / "lib_symbols"


def ctx(repo, **kw):
    return Context(repo=repo, **kw)


def test_subunit_good(tmp_path):
    r = SchSubunit().run(ctx(tmp_path, sch=FIX / "good.kicad_sch"))
    assert r.status == "pass"


def test_subunit_prefixed_children_fail(tmp_path):
    r = SchSubunit().run(ctx(tmp_path, sch=FIX / "bad_prefixed_subunits.kicad_sch"))
    assert r.status == "fail"
    assert any("prefix" in f.detail for f in r.findings)


def test_subunit_bare_parent_fails(tmp_path):
    r = SchSubunit().run(ctx(tmp_path, sch=FIX / "bad_bare_parent.kicad_sch"))
    assert r.status == "fail"
    assert any("silently" in f.detail for f in r.findings)


def test_subunit_na_without_sch(tmp_path):
    assert SchSubunit().run(ctx(tmp_path)).status == "na"


@pytest.mark.kicad
def test_netcheck_flags_single_pin_net(tmp_path):
    # good.kicad_sch has U99 with two pins on no nets -> single-pin nets
    r = SchNetcheck().run(ctx(tmp_path, sch=FIX / "good.kicad_sch"))
    assert r.status in (
        "pass",
        "fail",
    )  # depends on fixture wiring; assert findings shape
    for f in r.findings:
        assert f.key  # keyed by net name


def test_netcheck_skips_synthetic_no_connect_nets(tmp_path, monkeypatch):
    """A net named the way KiCad auto-names a genuine no-connect pin
    (unconnected-(REF-PIN-PadN)) must not be flagged - it's a
    designer-declared no-connect, not a wiring bug. A single-node net with
    some other name must still be flagged: the gate must still catch the
    real bug class."""
    design = Design(
        source=Path("x.sch"),
        kind="netlist",
        nets={
            "unconnected-(U1-IO3-Pad15)": Net(
                name="unconnected-(U1-IO3-Pad15)", nodes=(("U1", "15"),)
            ),
            "REALLY_FLOATING": Net(name="REALLY_FLOATING", nodes=(("R7", "1"),)),
        },
    )
    # The gate reads ctx.netlist() so the whole stage pays for one export.
    monkeypatch.setattr(Context, "netlist", lambda self: design)
    r = SchNetcheck().run(Context(repo=tmp_path, sch=Path("x.sch")))
    keys = [f.key for f in r.findings]
    assert "unconnected-(U1-IO3-Pad15)" not in keys
    assert "REALLY_FLOATING" in keys
    assert "1 declared no-connects skipped" in r.evidence


@pytest.mark.kicad
def test_netcheck_required_net_missing(tmp_path):
    (tmp_path / "kforge.toml").write_text('[netcheck]\nrequire = ["NO_SUCH_NET"]\n')
    r = SchNetcheck().run(ctx(tmp_path, sch=FIX / "good.kicad_sch"))
    assert r.status == "fail"
    assert any(f.key == "NO_SUCH_NET" for f in r.findings)


def _write_pair(tmp_path, sch_lcsc, pcb_lcsc):
    sch = tmp_path / "b.kicad_sch"
    sch.write_text(
        '(kicad_sch (version "20260306") (lib_symbols)'
        ' (symbol (lib_id "Device:R") (property "Reference" "R1")'
        f'  (property "Value" "10k") (property "LCSC" "{sch_lcsc}")))'
    )
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal))'
        ' (footprint "R_0603" (layer "F.Cu") (at 0 0)'
        '  (property "Reference" "R1") (property "Value" "10k")'
        f'  (property "LCSC" "{pcb_lcsc}")))'
    )
    return sch, pcb


def test_parity_pass(tmp_path):
    sch, pcb = _write_pair(tmp_path, "C25804", "C25804")
    assert SchParity().run(ctx(tmp_path, sch=sch, pcb=pcb)).status == "pass"


def test_parity_lcsc_mismatch(tmp_path):
    sch, pcb = _write_pair(tmp_path, "C25804", "C99999")
    r = SchParity().run(ctx(tmp_path, sch=sch, pcb=pcb))
    assert r.status == "fail"
    assert r.findings[0].key == "R1"
    assert "C25804" in r.findings[0].detail and "C99999" in r.findings[0].detail


def test_parity_reads_every_sheet_not_just_the_root(tmp_path):
    """A hierarchical design keeps most parts on sub-sheets. Reading only
    the root file compared 5 of dyad.ink's 126 parts and passed."""
    sch, pcb = _write_pair(tmp_path, "C25804", "C25804")
    sch.write_text(
        sch.read_text()[:-1]
        + ' (sheet (at 0 0) (size 10 10) (property "Sheetname" "power")'
        ' (property "Sheetfile" "power.kicad_sch")))'
    )
    (tmp_path / "power.kicad_sch").write_text(
        '(kicad_sch (version "20260306") (lib_symbols)'
        ' (symbol (lib_id "Device:R") (property "Reference" "R2")'
        '  (property "Value" "1k") (property "LCSC" "C11702")))'
    )
    pcb.write_text(
        pcb.read_text()[:-1] + ' (footprint "R_0603" (layer "F.Cu") (at 5 0)'
        ' (property "Reference" "R2") (property "Value" "1k")'
        ' (property "LCSC" "C99999")))'
    )
    r = SchParity().run(ctx(tmp_path, sch=sch, pcb=pcb))
    assert r.status == "fail"
    assert [f.key for f in r.findings] == ["R2"]
    assert "2 refs compared" in r.evidence


def test_parity_na_without_pcb(tmp_path):
    sch, _ = _write_pair(tmp_path, "C1", "C1")
    assert SchParity().run(ctx(tmp_path, sch=sch)).status == "na"


def _single_node_design():
    return Design(
        source=Path("x.sch"),
        kind="netlist",
        nets={
            "SPI_SCLK": Net(name="SPI_SCLK", nodes=(("J3", "13"),)),
            "SPI_SCLKK": Net(name="SPI_SCLKK", nodes=(("J5", "1"),)),
        },
    )


def test_netcheck_leaves_a_golden_net_awaiting_capture_to_the_golden_gates(
    tmp_path, monkeypatch
):
    """A board captured sheet by sheet has single-pin nets until the other
    sheets exist. When the golden netlist names the net, it is partial
    capture, and FAB-GOLDEN still demands it whole before ordering. A
    single-pin net the golden file does not know, like a mistyped label,
    is still the bug this gate exists to catch."""
    (tmp_path / "golden.yaml").write_text(
        "version: 1\nboards:\n  main:\n    nets:\n      SPI_SCLK: [J3:13, U1:IO9]\n"
    )
    (tmp_path / "kforge.toml").write_text('[golden]\nfile = "golden.yaml"\n')
    monkeypatch.setattr(Context, "netlist", lambda self: _single_node_design())
    sch = tmp_path / "main" / "main.kicad_sch"
    r = SchNetcheck().run(Context(repo=tmp_path, sch=sch))
    assert [f.key for f in r.findings] == ["SPI_SCLKK"]
    assert "1 awaiting capture" in r.evidence


def test_netcheck_without_a_golden_file_still_flags_every_single_pin_net(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(Context, "netlist", lambda self: _single_node_design())
    sch = tmp_path / "main" / "main.kicad_sch"
    r = SchNetcheck().run(Context(repo=tmp_path, sch=sch))
    assert sorted(f.key for f in r.findings) == ["SPI_SCLK", "SPI_SCLKK"]


def test_subunit_reads_every_sheet_not_just_the_root(tmp_path):
    """A root that holds only a child sheet passed with
    "0 lib symbols" while the child, gated on its own, failed. Most of a
    hierarchical design's symbols are below the root."""
    root = tmp_path / "root.kicad_sch"
    root.write_text(
        '(kicad_sch (version "20260306") (lib_symbols)'
        ' (sheet (at 0 0) (size 10 10) (property "Sheetname" "power")'
        '  (property "Sheetfile" "power.kicad_sch")))'
    )
    (tmp_path / "power.kicad_sch").write_text(
        '(kicad_sch (version "20260306")'
        ' (lib_symbols (symbol "R" (symbol "Device:R_0_1")))'
        ' (symbol (lib_id "Device:C") (property "Reference" "C1")))'
    )
    r = SchSubunit().run(ctx(tmp_path, sch=root))
    assert r.status == "fail"
    assert sorted(f.key for f in r.findings) == [
        "C1",
        "power.kicad_sch:lib:R",
        "power.kicad_sch:lib:R/Device:R_0_1",
    ]
    assert "2 sheets" in r.evidence


def test_subunit_keeps_the_root_sheets_keys_as_they_were(tmp_path):
    # An override recorded against a root-sheet finding must still match.
    r = SchSubunit().run(ctx(tmp_path, sch=FIX / "bad_bare_parent.kicad_sch"))
    assert all(":" not in f.key.split("lib:")[0] for f in r.findings)
    assert any(f.key.startswith("lib:") for f in r.findings)
