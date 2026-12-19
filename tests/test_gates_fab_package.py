"""FAB-PACKAGE: the fab package on disk was written from this board."""

import json

import pytest

from kforge import __version__
from kforge.board.package import MANIFEST, packages, write_manifest
from kforge.gates.base import Context
from kforge.gates.fab_package import FabPackage
from kforge.gates.overrides import Override

BOARD = "(kicad_pcb (version 20241229))"


def _repo(tmp_path, out="fab", write=True):
    """A board and a package of three files, with its manifest."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(BOARD)
    folder = tmp_path / out
    folder.mkdir(parents=True)
    files = []
    for name in ("gerbers.zip", "bom.csv", "cpl.csv"):
        (folder / name).write_text(f"{name} as written")
        files.append(folder / name)
    if write:
        write_manifest(folder, pcb, files)
    return pcb, folder


def _run(tmp_path, pcb, overrides=()):
    return FabPackage().run(Context(repo=tmp_path, pcb=pcb, overrides=list(overrides)))


def test_a_package_written_from_the_board_as_it_is_passes(tmp_path):
    pcb, _ = _repo(tmp_path)
    result = _run(tmp_path, pcb)
    assert result.status == "pass" and result.notes == []
    assert result.evidence == (
        "1 package(s) for this board, 1 written from it as it is now"
    )


def test_a_board_changed_after_its_package_was_written_is_refused(tmp_path):
    """The package and the board look the same age and the same size. Only
    what the package was written from says it is no longer the board's."""
    pcb, _ = _repo(tmp_path)
    pcb.write_text(BOARD.replace("20241229", "20241230"))
    result = _run(tmp_path, pcb)
    assert result.status == "fail"
    (f,) = result.findings
    assert f.key == "stale:fab"
    assert "written from an earlier state of b.kicad_pcb" in f.detail
    assert f.detail.endswith("kforge board fab --pcb b.kicad_pcb --out fab")


def test_a_board_saved_again_unchanged_still_matches(tmp_path):
    pcb, _ = _repo(tmp_path)
    pcb.write_text(BOARD)  # new date on disk, same content
    assert _run(tmp_path, pcb).status == "pass"


@pytest.mark.parametrize("name", ["gerbers.zip", "bom.csv", "cpl.csv"])
def test_a_file_changed_after_it_was_written_is_refused(tmp_path, name):
    pcb, folder = _repo(tmp_path)
    (folder / name).write_text("edited by hand")
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "changed:fab"
    assert f"{name} is not what `kforge board fab` wrote" in f.detail


def test_a_file_gone_from_the_package_is_refused(tmp_path):
    pcb, folder = _repo(tmp_path)
    (folder / "cpl.csv").unlink()
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "changed:fab" and "cpl.csv" in f.detail


def test_a_package_with_no_record_cannot_be_vouched_for(tmp_path):
    """One written by a kforge from before it kept a record, or by hand."""
    pcb, _ = _repo(tmp_path, write=False)
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "no-record:fab"
    assert f"it has no {MANIFEST}" in f.detail


def test_a_record_that_cannot_be_read_is_no_record(tmp_path):
    pcb, folder = _repo(tmp_path)
    (folder / MANIFEST).write_text("{not json")
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "no-record:fab" and "cannot be read" in f.detail


def test_na_when_the_board_has_no_package(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(BOARD)
    result = _run(tmp_path, pcb)
    assert result.status == "na"
    assert FabPackage().run(Context(repo=tmp_path)).status == "na"


def test_a_package_kept_outside_the_boards_folder_is_found_by_its_record(tmp_path):
    """ICARUS keeps rev-a2/fab/main beside rev-a2/main: the record names
    the board, so where the package sits does not matter."""
    (tmp_path / "rev" / "main").mkdir(parents=True)
    pcb = tmp_path / "rev" / "main" / "main.kicad_pcb"
    pcb.write_text(BOARD)
    folder = tmp_path / "rev" / "fab" / "main"
    folder.mkdir(parents=True)
    (folder / "gerbers.zip").write_text("x")
    write_manifest(folder, pcb, [folder / "gerbers.zip"])
    assert json.loads((folder / MANIFEST).read_text())["board"] == (
        "../../main/main.kicad_pcb"
    )
    assert _run(tmp_path, pcb).status == "pass"
    pcb.write_text(BOARD + " ")
    assert [f.key for f in _run(tmp_path, pcb).findings] == ["stale:rev/fab/main"]


def test_another_boards_package_is_not_this_boards(tmp_path):
    pcb, _ = _repo(tmp_path)
    other = tmp_path / "other.kicad_pcb"
    other.write_text(BOARD + " other")
    assert _run(tmp_path, other).status == "na"
    assert [p.state for p in packages(tmp_path, pcb)] == ["current"]


def test_each_of_a_boards_packages_is_checked(tmp_path):
    pcb, _ = _repo(tmp_path, out="fab/jlcpcb")
    folder = tmp_path / "fab" / "pcbway"
    folder.mkdir()
    (folder / "gerbers.zip").write_text("x")
    write_manifest(folder, pcb, [folder / "gerbers.zip"])
    (folder / "gerbers.zip").write_text("y")
    result = _run(tmp_path, pcb)
    assert [f.key for f in result.findings] == ["changed:fab/pcbway"]
    assert "2 package(s) for this board, 1 written from it" in result.evidence


def test_a_package_from_another_kforge_is_noted_not_refused(tmp_path):
    pcb, folder = _repo(tmp_path)
    manifest = json.loads((folder / MANIFEST).read_text())
    assert manifest["kforge"] == __version__
    manifest["kforge"] = "0.1.0"
    (folder / MANIFEST).write_text(json.dumps(manifest))
    result = _run(tmp_path, pcb)
    assert result.status == "pass"
    (note,) = result.notes
    assert "written by kforge 0.1.0" in note and __version__ in note


def test_the_record_of_an_order_already_placed_can_be_accepted(tmp_path):
    pcb, _ = _repo(tmp_path, write=False)
    kept = Override(
        gate="FAB-PACKAGE",
        key="no-record:fab",
        because="the package v3 was ordered with; kept as sent",
        date="2026-12-09",
    )
    assert _run(tmp_path, pcb, [kept]).status == "pass"


def test_a_copy_of_the_repo_inside_it_is_not_looked_in(tmp_path):
    pcb, _ = _repo(tmp_path)
    copy = tmp_path / ".claude" / "worktrees" / "a" / "fab"
    copy.mkdir(parents=True)
    (copy / "gerbers.zip").write_text("x")
    assert len(packages(tmp_path, pcb)) == 1


def test_the_command_to_write_it_again_survives_a_space_in_a_path(tmp_path):
    (tmp_path / "My Board").mkdir()
    pcb = tmp_path / "My Board" / "b.kicad_pcb"
    pcb.write_text(BOARD)
    folder = tmp_path / "My Board" / "fab"
    folder.mkdir()
    (folder / "gerbers.zip").write_text("x")
    (f,) = _run(tmp_path, pcb).findings
    assert f.detail.endswith(
        "kforge board fab --pcb 'My Board/b.kicad_pcb' --out 'My Board/fab'"
    )


def test_the_gate_runs_at_fab_only():
    from kforge import gates

    gate = next(g for g in gates.all_gates() if g.id == "FAB-PACKAGE")
    assert gate.stages == {"fab"}


def test_boards_sharing_a_folder_say_once_what_none_can_claim(tmp_path):
    """Five flex tails drawn in one folder, each with a package from before
    kforge kept a record: twenty-five findings said what five do."""
    pcb, _ = _repo(tmp_path, out="production/a", write=False)
    (tmp_path / "c.kicad_pcb").write_text(BOARD + " c")
    other = tmp_path / "production" / "b"
    other.mkdir()
    (other / "gerbers.zip").write_text("x")
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "no-record:."
    assert "2 package(s)" in f.detail
    assert "production/a, production/b" in f.detail
    # Once this board's package is written again, it is known by its record,
    # and what is left unrecorded is still said.
    write_manifest(
        tmp_path / "production" / "a",
        pcb,
        [tmp_path / "production" / "a" / "gerbers.zip"],
    )
    (f,) = _run(tmp_path, pcb).findings
    assert "1 package(s)" in f.detail and "production/b" in f.detail


def _other_kforge(tmp_path):
    pcb, folder = _repo(tmp_path)
    manifest = json.loads((folder / MANIFEST).read_text())
    manifest["kforge"] = "0.1.0"
    (folder / MANIFEST).write_text(json.dumps(manifest))
    return pcb


def test_the_version_note_is_printed_when_the_gate_passes(tmp_path, capsys):
    """The note was kept in --json but dropped from text: a note was printed
    only beside findings it explained, and this one explains none."""
    from kforge.cli import main

    pcb = _other_kforge(tmp_path)
    main(["gate", "--stage", "fab", "--repo", str(tmp_path), "--pcb", str(pcb)])
    out = capsys.readouterr().out
    assert "FAIL  FAB-PACKAGE" not in out and "PASS  FAB-PACKAGE" in out
    assert "written by kforge 0.1.0" in out


def test_a_note_that_explains_no_finding_is_still_not_printed(tmp_path, capsys):
    """A rules note on a gate with nothing left to explain stays quiet."""
    from kforge.cli import main

    pcb = _other_kforge(tmp_path)
    main(["gate", "--stage", "fab", "--repo", str(tmp_path), "--pcb", str(pcb)])
    out = capsys.readouterr().out
    assert "kforge board rules" not in out
