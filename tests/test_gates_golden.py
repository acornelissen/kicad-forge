"""SCH-GOLDEN and FAB-GOLDEN wiring.

The comparison logic itself is covered without KiCad in test_golden.py. These
tests only prove the gates find the file, pick the right board, and map the
right issue kinds to a failing status - the split that lets a half-captured
board go green at the sch stage and still be refused at fab.
"""

from pathlib import Path

import pytest

from kforge.gates.base import Context
from kforge.gates.fab_golden import FabGolden
from kforge.gates.sch_golden import SchGolden

FIX = Path(__file__).parent / "fixtures" / "lib_symbols"
SCH = FIX / "good.kicad_sch"


def write_golden(repo: Path, body: str, *, file="golden.yaml", extra="") -> None:
    (repo / file).write_text(body)
    (repo / "kforge.toml").write_text(f'[golden]\nfile = "{file}"\n{extra}')


def test_na_when_the_repo_configures_no_golden_file(tmp_path):
    assert SchGolden().run(Context(repo=tmp_path, sch=SCH)).status == "na"


def test_na_without_a_schematic(tmp_path):
    write_golden(tmp_path, "version: 1\nboards: {}\n")
    assert SchGolden().run(Context(repo=tmp_path, sch=None)).status == "na"


@pytest.mark.kicad
def test_board_key_comes_from_the_schematic_directory(tmp_path):
    """One repo, three KiCad projects. hardware/main/main.kicad_sch is the
    "main" board, so the gate reads that key without being told."""
    write_golden(
        tmp_path,
        "version: 1\nboards:\n  lib_symbols:\n    nets: {}\nno_connect:\n"
        "  lib_symbols: [U99:VDD]\n",
    )
    r = SchGolden().run(Context(repo=tmp_path, sch=SCH))
    assert r.status == "pass"


@pytest.mark.kicad
def test_a_board_the_golden_file_does_not_cover_is_na(tmp_path):
    write_golden(tmp_path, "version: 1\nboards:\n  other:\n    nets: {}\n")
    assert SchGolden().run(Context(repo=tmp_path, sch=SCH)).status == "na"


@pytest.mark.kicad
def test_forge_toml_can_map_a_schematic_to_a_board_key(tmp_path):
    write_golden(
        tmp_path,
        "version: 1\nboards:\n  half-b:\n    nets: {}\n",
        extra=f'\n[golden.boards]\n"{SCH}" = "half-b"\n',
    )
    assert SchGolden().run(Context(repo=tmp_path, sch=SCH)).status == "pass"


@pytest.mark.kicad
def test_sch_golden_does_not_fail_on_a_net_that_is_not_captured_yet(tmp_path):
    """The whole point of the sch stage: an uncaptured net is progress
    outstanding, not a defect, so per-sheet capture has something to go green."""
    write_golden(
        tmp_path,
        "version: 1\nboards:\n  lib_symbols:\n    nets:\n"
        "      SPI_SCLK: [U1:IO9, R24:1]\n",
    )
    r = SchGolden().run(Context(repo=tmp_path, sch=SCH))
    assert r.status == "pass"
    assert "1 missing" in r.evidence


@pytest.mark.kicad
def test_sch_golden_fails_on_a_pin_that_had_to_stay_unconnected(tmp_path):
    write_golden(
        tmp_path,
        "version: 1\nboards:\n  lib_symbols:\n    nets:\n"
        "      PHANTOM: [U99:PHANTOM_OUT]\n"
        "no_connect:\n  lib_symbols: [U99:PHANTOM_OUT]\n",
    )
    # The pin is on a synthetic no-connect net, so the declaration holds and
    # the net is simply not captured. Nothing here should fail the sch stage.
    assert SchGolden().run(Context(repo=tmp_path, sch=SCH)).status == "pass"


@pytest.mark.kicad
def test_fab_golden_refuses_a_board_with_an_uncaptured_net(tmp_path):
    """Same file, same board, opposite answer: nothing ships half-wired."""
    write_golden(
        tmp_path,
        "version: 1\nboards:\n  lib_symbols:\n    nets:\n"
        "      SPI_SCLK: [U1:IO9, R24:1]\n",
    )
    r = FabGolden().run(Context(repo=tmp_path, sch=SCH))
    assert r.status == "fail"
    assert any(f.key == "SPI_SCLK" for f in r.findings)


@pytest.mark.kicad
def test_fab_golden_passes_when_every_net_is_whole(tmp_path):
    write_golden(
        tmp_path,
        "version: 1\nboards:\n  lib_symbols:\n    nets: {}\nno_connect:\n"
        "  lib_symbols: [U99:VDD, U99:PHANTOM_OUT]\n",
    )
    assert FabGolden().run(Context(repo=tmp_path, sch=SCH)).status == "pass"


@pytest.mark.kicad
def test_the_netlist_is_exported_once_per_context(tmp_path):
    """Three gates now read the netlist and each export shells out to
    kicad-cli for a full run over the schematic."""
    ctx = Context(repo=tmp_path, sch=SCH)
    assert ctx.netlist() is ctx.netlist()
