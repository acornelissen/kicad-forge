"""kforge next: where a board is on the ladder, read from its files alone."""

import json

import pytest

from kforge.cli import main
from kforge.cli.next import survey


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
    return state.next


def _status(repo) -> dict:
    (state,) = survey(repo)
    return {s.id: s.status for s in state.stages}


def test_an_empty_repo_starts_at_the_circuit(tmp_path):
    step = _next(tmp_path)
    assert step.id == "circuit"
    assert step.tool == "SKiDL"
    assert any("kforge sch render" in cmd for cmd in step.run)


def test_a_skidl_circuit_not_yet_drawn_is_rendered_next(tmp_path):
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
    assert state.next.id == "schematic"
    assert state.next.run == ["kforge sch render --netlist build/b.net --out ."]
    assert state.stages[0].status == "done"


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


def test_a_package_on_disk_still_ends_at_the_fab_gate(tmp_path):
    repo = _repo(tmp_path, pcb=_pcb(*ROUTED))
    (repo / "fab").mkdir()
    (repo / "fab" / "gerbers.zip").write_text("")
    step = _next(repo)
    assert step.id == "fab"
    # next cannot tell whether the package matches the board, and says so.
    assert "not known to match" in step.evidence
    assert step.run == ["kforge gate --stage fab --pcb b.kicad_pcb"]


def test_only_one_stage_is_next_and_the_rest_keep_their_order(tmp_path):
    pcb = _pcb(OUTLINE, _part("R1", 5, 5), _part("R2", 9, 5))
    assert _status(_repo(tmp_path, pcb=pcb)) == {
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
    states = {s.name: s.next.id for s in survey(tmp_path)}
    assert states == {"a": "fab", "b": "board"}


def test_an_unreadable_board_does_not_hide_the_others(tmp_path):
    for name, text in (("a", _pcb(*ROUTED)), ("b", "(kicad_pcb (unclosed")):
        (tmp_path / name).mkdir()
        (tmp_path / name / f"{name}.kicad_sch").write_text(_sch(["R1", "R2"]))
        (tmp_path / name / f"{name}.kicad_pcb").write_text(text)
    states = {s.name: s.next for s in survey(tmp_path)}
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
        "circuit",
        "schematic",
        "board",
        "placement",
        "routing",
        "fab",
    ]
    routing = board["stages"][4]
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
