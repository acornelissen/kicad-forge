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
    # A warning about the run, kept apart from the notes that explain
    # findings (changed from notes when warnings got a field of their own).
    assert result.notes == []
    (warning,) = result.warnings
    assert "written by kforge 0.1.0" in warning and __version__ in warning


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
    # and what is left unrecorded is still said. Its record lists every file
    # in it, as `board fab` writes one: a file it left out would be a
    # leftover of its own.
    a = tmp_path / "production" / "a"
    write_manifest(a, pcb, [a / n for n in ("gerbers.zip", "bom.csv", "cpl.csv")])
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


# A package is found by any of its files, and an incomplete one is never n/a.


def test_a_package_whose_gerbers_are_gone_fails_not_na(tmp_path):
    """Deleting gerbers.zip left the manifest, BOM and CPL behind, and the
    gate said there was no package at all."""
    pcb, folder = _repo(tmp_path)
    (folder / "gerbers.zip").unlink()
    result = _run(tmp_path, pcb)
    assert result.status == "fail"
    (f,) = result.findings
    assert f.key == "changed:fab"
    assert "gerbers.zip" in f.detail and "gone" in f.detail


def test_assembly_files_with_no_gerbers_and_no_record_are_a_package(tmp_path):
    pcb, folder = _repo(tmp_path, write=False)
    (folder / "gerbers.zip").unlink()
    result = _run(tmp_path, pcb)
    assert result.status == "fail"
    (f,) = result.findings
    assert f.key == "no-record:fab"


def test_a_record_with_nothing_beside_it_is_still_a_package(tmp_path):
    pcb, folder = _repo(tmp_path)
    for name in ("gerbers.zip", "bom.csv", "cpl.csv"):
        (folder / name).unlink()
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "changed:fab"
    assert all(n in f.detail for n in ("gerbers.zip", "bom.csv", "cpl.csv"))


def test_an_assembly_file_the_record_does_not_list_is_a_leftover(tmp_path):
    """A board with nothing to assemble gets no BOM or CPL; a CPL from
    another house or an earlier run left beside it would be uploaded too."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(BOARD)
    folder = tmp_path / "fab"
    folder.mkdir()
    (folder / "gerbers.zip").write_text("x")
    write_manifest(folder, pcb, [folder / "gerbers.zip"])
    assert _run(tmp_path, pcb).status == "pass"
    (folder / "cpl.csv").write_text("from another run")
    (folder / "CPL_PCBWay.xlsx").write_text("from another house")
    (folder / "notes.txt").write_text("the order number")
    result = _run(tmp_path, pcb)
    assert result.status == "fail"
    # One finding for each file, so an accepted one does not wave through
    # the next file left there.
    assert [f.key for f in result.findings] == [
        "leftover:fab/CPL_PCBWay.xlsx",
        "leftover:fab/cpl.csv",
    ]
    assert "not in its kforge.package.json" in result.findings[0].detail


# The record says what the package was written for, not only from.


def _toml(tmp_path, body):
    (tmp_path / "kforge.toml").write_text(body)


def test_a_package_for_another_house_than_kforge_toml_names_fails(tmp_path):
    """Switching the board from JLCPCB to PCBWay left JLCPCB's package
    passing: nothing in it said which house it was for."""
    pcb, _ = _repo(tmp_path)
    assert (
        json.loads((tmp_path / "fab" / MANIFEST).read_text())["fab"]["vendor"]
        == "JLCPCB"
    )
    _toml(tmp_path, '[board]\nfab = "pcbway"\n')
    result = _run(tmp_path, pcb)
    assert result.status == "fail"
    (f,) = result.findings
    assert f.key == "house:fab"
    assert "JLCPCB" in f.detail and "PCBWay" in f.detail


def test_a_package_for_the_flex_process_is_not_the_rigid_ones(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(BOARD)
    folder = tmp_path / "fab"
    folder.mkdir()
    (folder / "gerbers.zip").write_text("x")
    _toml(tmp_path, '[board]\nfab = "jlcpcb-flex"\n')
    write_manifest(folder, pcb, [folder / "gerbers.zip"], repo=tmp_path)
    assert _run(tmp_path, pcb).status == "pass"
    _toml(tmp_path, '[board]\nfab = "jlcpcb"\n')
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "house:fab"


def test_naming_the_default_house_changes_nothing(tmp_path):
    pcb, _ = _repo(tmp_path)
    _toml(tmp_path, '[board]\nfab = "jlcpcb"\n')
    assert _run(tmp_path, pcb).status == "pass"


@pytest.mark.parametrize(
    "setting",
    ['silkscreen = ["B"]', "layers = 1", 'stiffener_layer = "User.3"'],
)
def test_a_changed_fab_setting_makes_the_package_stale(tmp_path, setting):
    pcb, _ = _repo(tmp_path)
    _toml(tmp_path, f"[board]\n{setting}\n")
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "stale:fab"
    assert setting.split(" ")[0] in f.detail


def test_a_setting_that_does_not_shape_the_package_changes_nothing(tmp_path):
    pcb, _ = _repo(tmp_path)
    _toml(tmp_path, '[nets."+3V3"]\nvolts = 3.3\n')
    assert _run(tmp_path, pcb).status == "pass"


def test_a_changed_project_file_makes_the_package_stale(tmp_path):
    """The project holds the text variables the silkscreen is plotted with."""
    pro = tmp_path / "b.kicad_pro"
    pro.write_text('{"text_variables": {"REV": "A"}}')
    pcb, _ = _repo(tmp_path)
    assert _run(tmp_path, pcb).status == "pass"
    pro.write_text('{"text_variables": {"REV": "B"}}')
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "stale:fab" and "b.kicad_pro" in f.detail


def test_a_changed_rotation_fact_makes_a_jlcpcb_package_stale(tmp_path):
    facts = tmp_path / "kforge.facts" / "rotations"
    facts.mkdir(parents=True)
    (facts / "C1.toml").write_text("rotation = 90\n")
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(BOARD)
    folder = tmp_path / "fab"
    folder.mkdir()
    (folder / "gerbers.zip").write_text("x")
    write_manifest(folder, pcb, [folder / "gerbers.zip"], repo=tmp_path)
    assert _run(tmp_path, pcb).status == "pass"
    (facts / "C1.toml").write_text("rotation = 180\n")
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "stale:fab" and "rotation facts" in f.detail


def test_a_record_from_before_kforge_kept_the_settings_is_not_current(tmp_path):
    """A 0.4.2 record names the board and its files, not the house or the
    settings: it cannot say the package is the one kforge.toml asks for."""
    pcb, folder = _repo(tmp_path)
    manifest = json.loads((folder / MANIFEST).read_text())
    for key in ("fab", "inputs"):
        manifest.pop(key, None)
    manifest["kforge"] = "0.4.2"
    (folder / MANIFEST).write_text(json.dumps(manifest))
    result = _run(tmp_path, pcb)
    assert result.status == "fail"
    (f,) = result.findings
    assert f.key == "legacy:fab"
    assert "kforge 0.4.2" in f.detail
    assert f.detail.endswith("kforge board fab --pcb b.kicad_pcb --out fab")


def test_a_package_written_for_another_house_on_purpose_is_rewritten_for_it(
    tmp_path,
):
    """A second package for PCBWay, kept beside the JLCPCB one kforge.toml
    names, is told apart and can be accepted; written again, it is written
    for PCBWay."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(BOARD)
    folder = tmp_path / "fab" / "pcbway"
    folder.mkdir(parents=True)
    (folder / "gerbers.zip").write_text("x")
    write_manifest(folder, pcb, [folder / "gerbers.zip"], house="pcbway")
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "house:fab/pcbway"
    kept = Override(
        gate="FAB-PACKAGE",
        key="house:fab/pcbway",
        because="a second quote from PCBWay",
        date="2026-12-19",
    )
    assert _run(tmp_path, pcb, [kept]).status == "pass"
    pcb.write_text(BOARD + " ")
    (f,) = _run(tmp_path, pcb, [kept]).findings
    assert f.key == "stale:fab/pcbway"
    assert f.detail.endswith(
        "kforge board fab --pcb b.kicad_pcb --out fab/pcbway --fab pcbway"
    )


def test_a_house_kforge_toml_names_that_kforge_does_not_know_is_refused(tmp_path):
    pcb, _ = _repo(tmp_path)
    _toml(tmp_path, '[board]\nfab = "nosuchfab"\n')
    result = _run(tmp_path, pcb)
    assert result.status == "fail"
    (f,) = result.findings
    assert f.key == "unchecked" and "nosuchfab" in f.detail


def test_a_record_naming_a_path_for_its_house_is_not_trusted(tmp_path):
    """The record is the repo's file: its house names a facts file, and is
    never followed as a path."""
    pcb, folder = _repo(tmp_path)
    manifest = json.loads((folder / MANIFEST).read_text())
    manifest["fab"].update(house="../../../etc/x", vendor="PCBWay")
    (folder / MANIFEST).write_text(json.dumps(manifest))
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "legacy:fab"


def test_the_version_warning_has_its_own_json_key(tmp_path, capsys):
    """An agent reading --json finds the warning under "warnings", not mixed
    into the notes that explain findings."""
    from kforge.cli import main

    pcb = _other_kforge(tmp_path)
    main(
        ["gate", "--stage", "fab", "--repo", str(tmp_path), "--pcb", str(pcb), "--json"]
    )
    report = json.loads(capsys.readouterr().out)
    (gate,) = [g for g in report["gates"] if g["gate"] == "FAB-PACKAGE"]
    assert "notes" not in gate
    assert any("written by kforge 0.1.0" in w for w in gate["warnings"])


def test_the_version_warning_is_printed_as_a_warning(tmp_path, capsys):
    from kforge.cli import main

    pcb = _other_kforge(tmp_path)
    main(["gate", "--stage", "fab", "--repo", str(tmp_path), "--pcb", str(pcb)])
    assert "warning: the package in fab was written by kforge 0.1.0" in (
        capsys.readouterr().out
    )


def _switch_repo(tmp_path, rotation, x="-3.1750"):
    """A board with the Cherry MX switch, whose shipped rotation was 180
    until 0.10.0, and a package that places it at `rotation`."""
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        "(kicad_pcb (version 20241229) (footprint "
        '"Button_Switch_Keyboard:SW_Cherry_MX_1.00u_PCB" (layer "F.Cu") (at 0 0)\n'
        ' (property "Reference" "SW3") (property "LCSC" "C49234237")\n'
        ' (pad "1" thru_hole circle (at 0 0) (size 2.2 2.2) (drill 1.5) (layers "*.Cu"))\n'
        ' (pad "2" thru_hole circle (at -6.35 2.54) (size 2.2 2.2) (drill 1.5)'
        ' (layers "*.Cu"))\n'
        + "".join(
            f' (pad "" np_thru_hole circle (at {hole} 5.08) (size {d} {d})'
            f' (drill {d}) (layers "*.Cu" "*.Mask"))\n'
            for hole, d in ((-7.62, 1.7), (-2.54, 4), (2.54, 1.7))
        )
        + "))"
    )
    folder = tmp_path / "fab"
    folder.mkdir()
    cpl = folder / "cpl.csv"
    cpl.write_text(
        f"Designator,Mid X,Mid Y,Layer,Rotation\nSW3,{x},-1.2700,Top,{rotation}\n"
    )
    write_manifest(folder, pcb, [cpl], repo=tmp_path)
    return pcb, cpl


def test_a_package_placed_by_a_rotation_kforge_has_since_corrected_is_stale(tmp_path):
    """The board, the settings and the repo's own facts are all as they
    were; the fact that changed is one kforge ships. 0.9.0 placed this
    switch half a turn round, and its package passed under 0.10.0."""
    pcb, _ = _switch_repo(tmp_path, 180)
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "stale:fab"
    assert "SW3 at 180, now 0" in f.detail


def test_a_package_placed_as_kforge_places_it_now_passes(tmp_path):
    pcb, _ = _switch_repo(tmp_path, "0.0000")  # however the angle is written
    assert _run(tmp_path, pcb).status == "pass"


def test_a_package_placed_by_another_origin_is_stale(tmp_path):
    pcb, _ = _switch_repo(tmp_path, 0, x="0.0000")
    (f,) = _run(tmp_path, pcb).findings
    assert "SW3 at (0, -1.27), now (-3.175, -1.27)" in f.detail


def test_a_package_that_misses_a_part_kforge_now_places_is_stale(tmp_path):
    pcb, cpl = _switch_repo(tmp_path, 0)
    cpl.write_text("Designator,Mid X,Mid Y,Layer,Rotation\nR1,1,1,Top,0\n")
    write_manifest(cpl.parent, pcb, [cpl], repo=tmp_path)
    (f,) = _run(tmp_path, pcb).findings
    assert "R1 is no longer placed" in f.detail and "SW3 is not in it" in f.detail


def test_a_placement_file_kforge_could_no_longer_write_is_not_current(tmp_path):
    """The part's fact no longer holds on its footprint: nothing says where
    the part goes, so the package cannot be called this board's."""
    pcb, cpl = _switch_repo(tmp_path, 0)
    pcb.write_text(pcb.read_text().replace("(at -6.35 2.54)", "(at 6.35 2.54)"))
    write_manifest(cpl.parent, pcb, [cpl], repo=tmp_path)
    (f,) = _run(tmp_path, pcb).findings
    assert f.key == "stale:fab" and "SW3" in f.detail


def test_another_houses_placements_owe_nothing_to_the_rotation_facts(tmp_path):
    (tmp_path / "kforge.toml").write_text('[board]\nfab = "pcbway"\n')
    pcb, _ = _switch_repo(tmp_path, 180, x="0.0000")
    assert _run(tmp_path, pcb).status == "pass"
