"""kforge next: where a board is on the ladder, read from its files alone."""

import json

import pytest

from kforge.cli import main
from kforge.cli.next import survey
from tests.typing_helpers import must


def _sch(refs) -> str:
    symbols = "".join(
        f'(symbol (lib_id "Device:R") (property "Reference" "{r}")'
        ' (property "Value" "10k"))'
        for r in refs
    )
    return f"(kicad_sch (version 20260306) {symbols})"


def _part(ref, x, y, net_a="A", net_b="B") -> str:
    return (
        f'(footprint "R_0603" (layer "F.Cu") (at {x} {y})'
        f' (property "Reference" "{ref}") (property "Value" "10k")'
        f' (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (net "{net_a}"))'
        f' (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (net "{net_b}")))'
    )


OUTLINE = '(gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts"))'


def _track(net) -> str:
    return f'(segment (start 0 0) (end 10 0) (width 0.2) (layer "F.Cu") (net "{net}"))'


def _pcb(*items) -> str:
    return (
        '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)) '
        + " ".join(items)
        + ")"
    )


def _repo(tmp_path, sch_refs=("R1", "R2"), pcb=None):
    (tmp_path / "b.kicad_pro").write_text("{}")
    (tmp_path / "b.kicad_sch").write_text(_sch(sch_refs))
    if pcb is not None:
        (tmp_path / "b.kicad_pcb").write_text(pcb)
    return tmp_path


def _next(repo):
    (state,) = survey(repo)
    return must(state.next)


def _status(repo) -> dict:
    (state,) = survey(repo)
    return {s.id: s.status for s in state.stages}


def _written(repo, brief="A board that lights a lamp from 5 V."):
    """The two files that come before the circuit, both done."""
    (repo / "decisions.md").write_text(
        f"# b\n\n## Brief\n\n{brief}\n\n## Decisions\n\n"
        "| # | Decision | Reasoning |\n| --- | --- | --- |\n"
        "| 1 | Red LED | Cheap |\n| 2 | 1k | 2.7 mA |\n"
    )
    (repo / "golden.yaml").write_text(
        "version: 1\nboards:\n  b:\n    nets:\n      VIN: [J1:1, R1:1]\n"
    )
    (repo / "kforge.toml").write_text('[golden]\nfile = "golden.yaml"\n')
    return repo


def test_an_empty_repo_starts_at_the_brief(tmp_path):
    (state,) = survey(tmp_path)
    step = must(state.next)
    assert step.id == "brief"
    assert step.tool == "decisions.md"
    assert step.you == "say what the board must do"
    assert "no decisions.md" in step.evidence
    assert any("## Brief" in line for line in step.run)
    # Strict: nothing after the next rung is shown.
    assert [s.status for s in state.stages[1:]] == ["later"] * 7
    assert all(not s.evidence and not s.run for s in state.stages[1:])


def test_the_starters_brief_holds_a_board_wherever_it_is(tmp_path):
    from kforge.cli.next import STARTER_BRIEF

    repo = _written(_repo(tmp_path, pcb=_pcb(*ROUTED)), brief=STARTER_BRIEF + " Say.")
    (state,) = survey(repo)
    assert must(state.next).id == "brief"
    assert must(state.next).evidence == "decisions.md still has the starter's Brief"
    assert must(state.next).check == "kforge decisions lint decisions.md"
    assert [s.status for s in state.stages[1:]] == ["later"] * 7


def test_the_starter_kforge_new_writes_starts_at_its_brief(tmp_path):
    """The words next looks for are the ones the scaffold writes."""
    assert main(["new", str(tmp_path / "blinky")]) == 0
    (state,) = survey(tmp_path / "blinky")
    assert must(state.next).id == "brief"
    assert "starter's Brief" in must(state.next).evidence


def test_an_empty_brief_section_is_not_a_brief(tmp_path):
    step = _next(_written(tmp_path, brief=""))
    assert step.id == "brief"
    assert step.evidence == "the Brief section of decisions.md is empty"


def test_a_written_brief_is_done_and_the_golden_netlist_is_next(tmp_path):
    _written(tmp_path)
    (tmp_path / "golden.yaml").unlink()
    (tmp_path / "kforge.toml").write_text("")
    (state,) = survey(tmp_path)
    brief, golden = state.stages[:2]
    assert brief.status == "done"
    assert brief.evidence == "2 decisions in decisions.md"
    assert must(state.next) is golden
    assert golden.evidence == "kforge.toml names no golden netlist"
    assert golden.tool == "the datasheets"
    assert any("[golden]" in line for line in golden.run)


def test_with_both_written_the_circuit_is_next(tmp_path):
    (state,) = survey(_written(tmp_path))
    assert [s.status for s in state.stages[:3]] == ["done", "done", "next"]
    assert state.stages[1].evidence == "1 nets for b in golden.yaml"
    step = must(state.next)
    assert step.id == "circuit"
    assert step.tool == "SKiDL"
    assert any("kforge sch render" in cmd for cmd in step.run)


def test_a_decisions_file_in_docs_is_found(tmp_path):
    _written(tmp_path)
    (tmp_path / "docs").mkdir()
    (tmp_path / "decisions.md").rename(tmp_path / "docs" / "decisions.md")
    (state,) = survey(tmp_path)
    assert state.stages[0].evidence == "2 decisions in docs/decisions.md"
    assert state.stages[0].check == "kforge decisions lint docs/decisions.md"


def test_a_decisions_file_with_no_brief_section_is_taken_as_written(tmp_path):
    # A log kept before `kforge new` existed has its brief in its own words.
    _written(tmp_path)
    (tmp_path / "decisions.md").write_text("# Log\n\n| 1 | LED | Cheap |\n")
    (state,) = survey(tmp_path)
    assert state.stages[0].status == "done"
    assert "it has no Brief section" in state.stages[0].evidence


def test_a_board_with_neither_file_is_not_sent_back_to_the_start(tmp_path):
    """A board drawn by hand enters the ladder where it is."""
    (state,) = survey(_repo(tmp_path))
    brief, golden = state.stages[:2]
    assert (brief.status, golden.status) == ("done", "done")
    assert brief.evidence == "this repo has no decisions.md"
    assert "names no golden netlist" in golden.evidence
    assert must(state.next).id == "board"


def test_a_golden_netlist_named_and_missing_holds_a_board_wherever_it_is(tmp_path):
    # SCH-GOLDEN refuses a repo in this state.
    repo = _written(_repo(tmp_path, pcb=_pcb(*ROUTED)))
    (repo / "golden.yaml").unlink()
    step = _next(repo)
    assert step.id == "golden"
    assert step.evidence == "golden.yaml is named in kforge.toml and is not there"


def test_a_golden_netlist_that_cannot_be_read_is_next(tmp_path):
    repo = _written(tmp_path)
    (repo / "golden.yaml").write_text("version: 7\n")
    step = _next(repo)
    assert step.id == "golden"
    assert "version 7" in step.evidence


def test_a_golden_netlist_with_no_nets_for_the_board(tmp_path):
    repo = _written(tmp_path)
    (repo / "golden.yaml").write_text("version: 1\nboards:\n  b:\n    nets: {}\n")
    step = _next(repo)
    assert step.id == "golden"
    assert "lists no nets" in step.evidence
    # Once the circuit exists the gate decides, not next.
    _repo(repo)
    (state,) = survey(repo)
    assert state.stages[1].status == "done"
    assert must(state.next).id == "board"


def test_the_golden_board_is_found_by_the_name_the_config_gives_it(tmp_path):
    repo = _written(_repo(tmp_path))
    (repo / "golden.yaml").write_text(
        "version: 1\nboards:\n  amp:\n    nets:\n      A: [R1:1]\n      B: [R1:2]\n"
    )
    (repo / "kforge.toml").write_text(
        '[golden]\nfile = "golden.yaml"\n[golden.boards]\n"b.kicad_sch" = "amp"\n'
    )
    (state,) = survey(repo)
    assert state.stages[1].evidence == "2 nets for amp in golden.yaml"


def test_a_skidl_circuit_not_yet_drawn_is_rendered_next(tmp_path):
    _written(tmp_path)
    (tmp_path / "circuits").mkdir()
    # The entry point writes the netlist; a module it imports does not.
    (tmp_path / "circuits" / "a_parts.py").write_text("from skidl import Part\n")
    (tmp_path / "circuits" / "board.py").write_text(
        "from skidl import generate_netlist\ngenerate_netlist()\n"
    )
    step = _next(tmp_path)
    assert step.id == "circuit"
    assert "circuits/board.py" in step.evidence
    assert step.run == ["kforge sch render --circuit circuits/board.py --out ."]


def test_a_netlist_with_no_schematic_is_rendered_next(tmp_path):
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "b.net").write_text("(export)")
    (state,) = survey(tmp_path)
    assert must(state.next).id == "schematic"
    assert must(state.next).run == ["kforge sch render --netlist build/b.net --out ."]
    assert state.stages[2].status == "done"


def test_a_schematic_with_no_board_is_synced_next(tmp_path):
    repo = _repo(tmp_path)
    (repo / "outline.dxf").write_text("")
    step = _next(repo)
    assert step.id == "board"
    assert step.run == [
        (
            "kforge board sync --sch b.kicad_sch --pcb b.kicad_pcb"
            " --outline outline.dxf --layer OUTLINE=Edge.Cuts"
        ),
        # A new board declares no copper weight or finish, and the fab gates
        # refuse it until it does.
        "kforge board stackup --pcb b.kicad_pcb --copper-oz <oz> --finish <finish>",
        # KiCad's own minimums are not the house's, and two are zero.
        "kforge board rules --pcb b.kicad_pcb",
    ]
    assert step.tool == "KiCad (pcbnew)"


def test_a_board_missing_schematic_parts_is_behind(tmp_path):
    repo = _repo(tmp_path, ("R1", "R2", "R3"), _pcb(OUTLINE, _part("R1", 5, 5)))
    step = _next(repo)
    assert step.id == "board"
    assert "2 schematic parts have no footprint" in step.evidence
    assert "R2, R3" in step.evidence


def test_a_footprint_with_no_symbol_does_not_make_the_board_behind(tmp_path):
    # Mounting holes, fiducials and logos live on the board alone.
    pcb = _pcb(
        OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5), _part("H1", 20, 20, "", "")
    )
    assert _status(_repo(tmp_path, pcb=pcb))["board"] == "done"


def test_parts_on_one_spot_are_unplaced(tmp_path):
    pcb = _pcb(OUTLINE, _part("R1", 0, 0), _part("R2", 0, 0))
    step = _next(_repo(tmp_path, pcb=pcb))
    assert step.id == "placement"
    assert "2 parts sit on top of another: R1, R2" in step.evidence
    assert any("kforge board place" in cmd for cmd in step.run)


def test_a_board_with_no_outline_is_not_placed(tmp_path):
    pcb = _pcb(_part("R1", 5, 5), _part("R2", 9, 5))
    step = _next(_repo(tmp_path, pcb=pcb))
    assert step.id == "placement"
    assert "no outline" in step.evidence


def test_nets_with_no_copper_are_routed_next(tmp_path):
    pcb = _pcb(OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5), _track("A"))
    step = _next(_repo(tmp_path, pcb=pcb))
    assert step.id == "routing"
    assert step.tool == "Freerouting"
    assert "1 of 2 nets have no copper: B" in step.evidence
    assert step.run[0] == "kforge board route --pcb b.kicad_pcb"
    assert step.check == "kforge gate --stage layout --pcb b.kicad_pcb"


def test_a_net_on_one_pad_needs_no_copper(tmp_path):
    pcb = _pcb(
        OUTLINE,
        _part("R1", 5, 5, "A", "LONE"),
        _part("R2", 9, 5, "A", "unconnected-(R2-Pad2)"),
        _track("A"),
    )
    assert _status(_repo(tmp_path, pcb=pcb))["routing"] == "done"


ROUTED = (OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5), _track("A"), _track("B"))


def test_a_routed_board_needs_its_fab_package(tmp_path):
    step = _next(_repo(tmp_path, pcb=_pcb(*ROUTED)))
    assert step.id == "fab"
    assert step.run == [
        "kforge board fab --pcb b.kicad_pcb --out fab",
        "kforge gate --stage fab --pcb b.kicad_pcb",
    ]
    assert step.you == "place the order"


def _package(repo, pcb="b.kicad_pcb", record=True):
    from kforge.board.package import write_manifest

    (repo / "fab").mkdir()
    (repo / "fab" / "gerbers.zip").write_text("gerbers")
    if record:
        write_manifest(repo / "fab", repo / pcb, [repo / "fab" / "gerbers.zip"])


def test_a_package_written_from_the_board_ends_at_the_fab_gate(tmp_path):
    repo = _repo(tmp_path, pcb=_pcb(*ROUTED))
    _package(repo)
    step = _next(repo)
    assert step.id == "fab"
    assert step.evidence == "the package in fab was written from the board as it is"
    assert step.run == ["kforge gate --stage fab --pcb b.kicad_pcb"]


def test_a_package_from_an_earlier_board_is_written_again(tmp_path):
    """next could only say a package was "not known to match". It reads
    what the package was written from, by content: a fresh clone gives
    every file the same date."""
    repo = _repo(tmp_path, pcb=_pcb(*ROUTED))
    _package(repo)
    (repo / "b.kicad_pcb").write_text(_pcb(*ROUTED, _track("A")))
    step = _next(repo)
    assert step.id == "fab"
    assert step.evidence == (
        "the package in fab: it was written from an earlier state of b.kicad_pcb"
    )
    assert step.run == [
        "kforge board fab --pcb b.kicad_pcb --out fab",
        "kforge gate --stage fab --pcb b.kicad_pcb",
    ]


def test_a_package_with_no_record_is_written_again(tmp_path):
    repo = _repo(tmp_path, pcb=_pcb(*ROUTED))
    _package(repo, record=False)
    step = _next(repo)
    assert "it has no kforge.package.json" in step.evidence
    assert step.run[0] == "kforge board fab --pcb b.kicad_pcb --out fab"


def test_only_one_stage_is_next_and_the_rest_keep_their_order(tmp_path):
    pcb = _pcb(OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5))
    assert _status(_repo(tmp_path, pcb=pcb)) == {
        "brief": "done",
        "golden": "done",
        "circuit": "done",
        "schematic": "done",
        "board": "done",
        "placement": "done",
        "routing": "next",
        "fab": "later",
    }


def test_a_board_named_in_the_config_counts_before_it_exists(tmp_path):
    (tmp_path / "hw").mkdir()
    (tmp_path / "hw" / "b.kicad_sch").write_text(_sch(["R1"]))
    (tmp_path / "kforge.toml").write_text(
        '[board]\nsch = "hw/b.kicad_sch"\npcb = "hw/b.kicad_pcb"\n'
    )
    step = _next(tmp_path)
    assert step.id == "board"
    assert "--sch hw/b.kicad_sch --pcb hw/b.kicad_pcb" in step.run[0]


def test_each_board_in_a_repo_gets_its_own_ladder(tmp_path):
    for name, items in (("a", ROUTED), ("b", (OUTLINE, _part("R1", 0, 0)))):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.kicad_sch").write_text(_sch(["R1", "R2"]))
        (tmp_path / name / f"{name}.kicad_pcb").write_text(_pcb(*items))
    states = {s.name: must(s.next).id for s in survey(tmp_path)}
    assert states == {"a": "fab", "b": "board"}


def test_an_unreadable_board_does_not_hide_the_others(tmp_path):
    for name, text in (("a", _pcb(*ROUTED)), ("b", "(kicad_pcb (unclosed")):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.kicad_sch").write_text(_sch(["R1", "R2"]))
        (tmp_path / name / f"{name}.kicad_pcb").write_text(text)
    states = {s.name: must(s.next) for s in survey(tmp_path)}
    assert states["a"].id == "fab"
    assert "could not read" in states["b"].evidence
    assert states["b"].run == ["kforge doctor"]


def test_a_path_with_a_space_is_printed_as_one_argument(tmp_path):
    (tmp_path / "My Board").mkdir()
    (tmp_path / "My Board" / "b.kicad_sch").write_text(_sch(["R1"]))
    (tmp_path / "My Board" / "b.kicad_pro").write_text("{}")
    step = _next(tmp_path)
    assert "--sch 'My Board/b.kicad_sch' --pcb 'My Board/b.kicad_pcb'" in step.run[0]


def test_next_writes_nothing(tmp_path):
    repo = _repo(tmp_path, pcb=_pcb(*ROUTED))
    before = {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()}
    assert main(["next", str(repo)]) == 0
    assert {p: p.read_bytes() for p in repo.rglob("*") if p.is_file()} == before


def test_text_output_marks_the_next_stage_and_its_commands(tmp_path, capsys):
    pcb = _pcb(OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5))
    assert main(["next", str(_repo(tmp_path, pcb=pcb))]) == 0
    out = capsys.readouterr().out
    assert "  done  board " in out
    assert "  NEXT  routing " in out
    assert "        run:   kforge board route --pcb b.kicad_pcb" in out
    assert "        check: kforge gate --stage layout --pcb b.kicad_pcb" in out
    assert "        tool:  Freerouting" in out
    assert "        you:   review power loops and tight escapes" in out


def test_json_output_is_the_same_ladder(tmp_path, capsys):
    pcb = _pcb(OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5))
    assert main(["next", str(_repo(tmp_path, pcb=pcb)), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    (board,) = data["boards"]
    assert board["name"] == "b" and board["next"] == "routing"
    assert [s["id"] for s in board["stages"]] == [
        "brief",
        "golden",
        "circuit",
        "schematic",
        "board",
        "placement",
        "routing",
        "fab",
    ]
    routing = board["stages"][6]
    assert routing["status"] == "next" and routing["tool"] == "Freerouting"


def test_a_schematic_the_config_names_is_rendered_under_that_name(tmp_path):
    (tmp_path / "circuits").mkdir()
    (tmp_path / "circuits" / "board.py").write_text("generate_netlist()\n")
    (tmp_path / "kforge.toml").write_text(
        '[board]\nsch = "hw/amp.kicad_sch"\npcb = "hw/amp.kicad_pcb"\n'
    )
    assert _next(tmp_path).run == [
        "kforge sch render --circuit circuits/board.py --out hw --name amp"
    ]


def test_stitching_is_suggested_only_for_a_board_with_planes(tmp_path):
    bare = _pcb(OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5))
    assert _next(_repo(tmp_path, pcb=bare)).run == [
        "kforge board route --pcb b.kicad_pcb"
    ]
    plane = '(zone (net "A") (net_name "A") (layer "F.Cu") (polygon (pts (xy 0 0) (xy 9 0) (xy 9 9))))'
    (tmp_path / "b.kicad_pcb").write_text(
        _pcb(OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5), plane)
    )
    assert _next(tmp_path).run == [
        "kforge board route --pcb b.kicad_pcb",
        "kforge board stitch --pcb b.kicad_pcb --net A",
    ]


# --- folders that hold copies, not the repo's own boards


@pytest.mark.parametrize(
    "folder", [".claude/worktrees/agent-1", "kicad-forge-src/tests"]
)
def test_a_copy_of_the_repo_inside_it_is_not_another_board(tmp_path, folder):
    """An agent's worktree under .claude/worktrees holds a whole copy of the
    repo; the gate workflow checks kicad-forge out inside the workspace.
    Neither is this repo's board or library."""
    from kforge.cli.discover import discover
    from kforge.harness.mise_stubs import boards
    from kforge.model.footprint_lib import find_footprint_libraries
    from kforge.sch.library import find_symbol_libraries

    for root in (tmp_path, tmp_path / folder):
        (root / "lib.pretty").mkdir(parents=True)
        (root / "lib.pretty" / "R.kicad_mod").write_text("(footprint)")
        (root / "lib.kicad_sym").write_text("(kicad_symbol_lib)")
        (root / "b.kicad_sch").write_text(_sch(["R1"]))
        (root / "b.kicad_pcb").write_text(_pcb(OUTLINE))

    assert discover(tmp_path) == (tmp_path / "b.kicad_sch", tmp_path / "b.kicad_pcb")
    assert [name for name, _, _ in boards(tmp_path)] == ["b"]
    assert find_footprint_libraries(tmp_path) == [
        tmp_path / "lib.pretty" / "R.kicad_mod"
    ]
    assert find_symbol_libraries(tmp_path) == [tmp_path / "lib.kicad_sym"]
    assert [s.name for s in survey(tmp_path)] == ["b"]


# --- boards that share a folder, and pairs the config names


def _shared_folder(repo):
    """Two routed boards in one folder, each with its own schematic."""
    (repo / "hw").mkdir()
    for name in ("a", "b"):
        (repo / "hw" / f"{name}.kicad_sch").write_text(_sch(["R1", "R2"]))
        (repo / "hw" / f"{name}.kicad_pcb").write_text(_pcb(*ROUTED))
    return repo


def test_two_boards_in_one_folder_get_their_own_fab_folders(tmp_path):
    """Both boards were told `--out hw/fab`, so the second package written
    went over the first, and the first board's order went out with the
    second board's files."""
    states = {s.name: must(s.next) for s in survey(_shared_folder(tmp_path))}
    assert states["a"].run[0] == "kforge board fab --pcb hw/a.kicad_pcb --out hw/fab/a"
    assert states["b"].run[0] == "kforge board fab --pcb hw/b.kicad_pcb --out hw/fab/b"


def test_a_package_with_no_record_in_a_shared_folder_is_not_written_by_both(
    tmp_path,
):
    """A package with no manifest names no board, so it is taken as each
    board's in its folder. Writing it again where it is would send both
    boards to the one folder."""
    repo = _shared_folder(tmp_path)
    (repo / "hw" / "fab").mkdir()
    (repo / "hw" / "fab" / "gerbers.zip").write_text("gerbers")
    states = {s.name: must(s.next) for s in survey(repo)}
    assert "it has no kforge.package.json" in states["a"].evidence
    assert states["a"].run[0] == "kforge board fab --pcb hw/a.kicad_pcb --out hw/fab/a"
    assert states["b"].run[0] == "kforge board fab --pcb hw/b.kicad_pcb --out hw/fab/b"


def test_a_lone_board_in_its_folder_keeps_fab(tmp_path):
    """One board per folder is the usual repo: its package stays in fab."""
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.kicad_sch").write_text(_sch(["R1", "R2"]))
        (tmp_path / name / f"{name}.kicad_pcb").write_text(_pcb(*ROUTED))
    states = {s.name: must(s.next) for s in survey(tmp_path)}
    assert states["a"].run[0] == "kforge board fab --pcb a/a.kicad_pcb --out a/fab"


def test_a_configured_schematic_that_is_missing_holds_the_board(tmp_path):
    """kforge.toml names the schematic and it is not there. next read that
    as a board with no schematic at all, and walked it on to fab."""
    (tmp_path / "hw").mkdir()
    (tmp_path / "hw" / "b.kicad_pcb").write_text(_pcb(*ROUTED))
    (tmp_path / "kforge.toml").write_text(
        '[board]\nsch = "hw/b.kicad_sch"\npcb = "hw/b.kicad_pcb"\n'
    )
    (state,) = survey(tmp_path)
    status = {s.id: s.status for s in state.stages}
    assert must(state.next).id in ("circuit", "schematic")
    assert "hw/b.kicad_sch is named in kforge.toml and is not there" in (
        must(state.next).evidence
    )
    assert status["fab"] == "later"
    # What it says to run draws the schematic under the name the config gives.
    assert any(r.endswith("--out hw --name b") for r in must(state.next).run)
    assert "stands alone" not in " ".join(s.evidence for s in state.stages)


def test_a_board_with_no_schematic_named_stands_alone(tmp_path):
    """No schematic named and none found: a board drawn on its own."""
    (tmp_path / "b.kicad_pcb").write_text(_pcb(*ROUTED))
    (state,) = survey(tmp_path)
    assert state.stages[3].evidence == "no schematic; the board stands alone"
    assert must(state.next).id == "fab"


def _split_pair(repo):
    """A board whose schematic and pcb the config names in two folders."""
    (repo / "schematic").mkdir()
    (repo / "layout").mkdir()
    (repo / "schematic" / "main.kicad_sch").write_text(_sch(["R1", "R2"]))
    (repo / "layout" / "main.kicad_pcb").write_text(
        _pcb(OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5))
    )
    (repo / "kforge.toml").write_text(
        '[board]\nsch = "schematic/main.kicad_sch"\npcb = "layout/main.kicad_pcb"\n'
    )
    return repo


def test_the_gate_next_prints_checks_the_pair_the_config_names(
    tmp_path, capsys, monkeypatch
):
    """next printed `kforge gate --pcb layout/main.kicad_pcb`. The gate
    looked for a schematic beside the board, found none, and checked the
    board as if it had no schematic."""
    import shlex

    from kforge import gates

    monkeypatch.setattr(gates, "all_gates", list)
    repo = _split_pair(tmp_path)
    step = _next(repo)
    assert step.id == "routing"
    argv = shlex.split(step.check)[1:]
    main([*argv, "--repo", str(repo), "--json"])
    ran = json.loads(capsys.readouterr().out)
    assert (ran["sch"], ran["pcb"]) == (
        "schematic/main.kicad_sch",
        "layout/main.kicad_pcb",
    )


def test_a_kicad_autosave_beside_a_board_is_not_a_second_board(tmp_path):
    """KiCad writes _autosave-<board>.kicad_pcb beside a board open in it.
    That is not another board, so the board keeps fab/ for itself."""
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "a.kicad_sch").write_text(_sch(["R1", "R2"]))
    (tmp_path / "a" / "a.kicad_pcb").write_text(_pcb(*ROUTED))
    (tmp_path / "a" / "_autosave-a.kicad_pcb").write_text(_pcb(*ROUTED))
    states = {s.name: must(s.next) for s in survey(tmp_path)}
    assert "_autosave-a" not in states
    assert states["a"].run[0] == "kforge board fab --pcb a/a.kicad_pcb --out a/fab"
