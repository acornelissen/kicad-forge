"""kforge board fab never writes over another board's package."""

from __future__ import annotations

from pathlib import Path

import pytest

from kforge.board.package import MANIFEST, write_manifest
from kforge.cli import main


@pytest.fixture
def wrote(monkeypatch):
    """export_fab replaced by a stand-in that records where it would write:
    the refusal comes before anything is plotted, so no kicad-cli is needed."""
    from kforge.board import fab

    calls: list[Path] = []

    def export_fab(pcb, out, repo=None, house=None, fetch=None):
        calls.append(Path(out))
        return fab.FabReport(
            out=Path(out), layers=["F.Cu"], bom_lines=0, placed=0,
            vendor="JLCPCB", drills=[], notes=[],
        )  # fmt: skip

    monkeypatch.setattr(fab, "export_fab", export_fab)
    return calls


def _two_boards(repo):
    (repo / "hw" / "fab").mkdir(parents=True)
    for name in ("a", "b"):
        (repo / "hw" / f"{name}.kicad_pcb").write_text(f"(kicad_pcb {name})")
    (repo / "hw" / "fab" / "gerbers.zip").write_text("a's gerbers")
    write_manifest(
        repo / "hw" / "fab", repo / "hw" / "a.kicad_pcb",
        [repo / "hw" / "fab" / "gerbers.zip"],
    )  # fmt: skip
    return repo / "hw" / "fab"


def _fab(repo, pcb, out, *extra):
    return main(
        ["board", "fab", "--repo", str(repo), "--pcb", str(pcb), "--out", str(out),
         *extra]
    )  # fmt: skip


def test_a_folder_holding_another_boards_package_is_refused(tmp_path, wrote, capsys):
    """Two boards in one folder were both told `--out fab`: the second run
    wrote its gerbers over the first board's package, and nothing said so."""
    out = _two_boards(tmp_path)
    before = (out / MANIFEST).read_text()
    assert _fab(tmp_path, tmp_path / "hw" / "b.kicad_pcb", out) == 2
    err = capsys.readouterr().err
    assert "a.kicad_pcb" in err and "--force" in err
    assert wrote == []
    assert (out / MANIFEST).read_text() == before


def test_force_writes_over_another_boards_package(tmp_path, wrote):
    out = _two_boards(tmp_path)
    assert _fab(tmp_path, tmp_path / "hw" / "b.kicad_pcb", out, "--force") == 0
    assert wrote == [out]


def test_a_boards_own_package_is_written_again(tmp_path, wrote):
    out = _two_boards(tmp_path)
    assert _fab(tmp_path, tmp_path / "hw" / "a.kicad_pcb", out) == 0
    assert wrote == [out]


def test_a_folder_with_no_manifest_is_written(tmp_path, wrote):
    """A package from before manifests names no board. It is written over,
    as it always was: refusing it would strand every older package."""
    (tmp_path / "fab").mkdir()
    (tmp_path / "fab" / "gerbers.zip").write_text("old")
    (tmp_path / "b.kicad_pcb").write_text("(kicad_pcb)")
    assert _fab(tmp_path, tmp_path / "b.kicad_pcb", tmp_path / "fab") == 0
    assert wrote == [tmp_path / "fab"]


def test_a_folder_whose_manifest_cannot_be_read_is_refused(tmp_path, wrote, capsys):
    """Nothing says whose package it is, so it may be another board's."""
    out = _two_boards(tmp_path)
    (out / MANIFEST).write_text("{not json")
    assert _fab(tmp_path, tmp_path / "hw" / "b.kicad_pcb", out) == 2
    assert "--force" in capsys.readouterr().err
    assert wrote == []
