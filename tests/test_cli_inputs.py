"""What kforge does with an input it cannot use, and what its help says.

Exit codes: 0 the command did its job (a gate run: shippable), 1 a gate
run found something, 2 the command could not run as asked. A missing board
used to end in a Python traceback and exit 1, which a CI job reads as "the
board has findings".
"""

import argparse

import pytest

from kforge.cli import build_parser, main

BOARD = '(kicad_pcb (version 20241229) (layers (0 "F.Cu" signal)))'


def _refused(capsys, argv):
    code = main([str(a) for a in argv])
    err = capsys.readouterr().err
    assert code == 2, err
    assert "Traceback" not in err
    lines = err.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith("error: "), err
    return lines[0]


@pytest.mark.parametrize(
    "argv",
    [
        ["board", "diff", "{missing}", "{missing}"],
        ["bom", "diff", "{missing}", "{missing}"],
        ["bom", "html", "{missing}"],
        ["board", "fab", "--pcb", "{missing}", "--out", "{tmp}/fab"],
        ["sch", "render", "--netlist", "{tmp}/nope.net", "--out", "{tmp}/sch"],
        ["decisions", "lint", "{tmp}/nope.md"],
        ["facts", "coverage", "--pcb", "{missing}"],
    ],
)
def test_a_file_that_is_not_there_is_an_error_not_a_traceback(tmp_path, capsys, argv):
    missing = tmp_path / "nope.kicad_pcb"
    argv = [a.format(missing=missing, tmp=tmp_path) for a in argv]
    said = _refused(capsys, argv)
    assert "nope." in said and "no such file" in said


def test_a_folder_given_for_a_file_is_an_error(tmp_path, capsys):
    said = _refused(capsys, ["board", "diff", tmp_path, tmp_path])
    assert str(tmp_path) in said and "folder" in said


def test_a_board_that_is_not_a_board_names_the_file(tmp_path, capsys):
    bad = tmp_path / "bad.kicad_pcb"
    bad.write_text("this is not a board")
    said = _refused(capsys, ["bom", "diff", bad, bad])
    assert "bad.kicad_pcb" in said


def test_a_board_that_is_not_text_names_the_file(tmp_path, capsys):
    bad = tmp_path / "bin.kicad_pcb"
    bad.write_bytes(b"\xff\xfe\x00binary")
    said = _refused(capsys, ["bom", "html", bad, "-o", tmp_path / "x.html"])
    assert "bin.kicad_pcb" in said and "text" in said


def test_a_config_that_is_not_toml_names_the_file(tmp_path, capsys):
    (tmp_path / "kforge.toml").write_text("[board\nfab = ")
    (tmp_path / "b.kicad_pcb").write_text(BOARD)
    said = _refused(capsys, ["gate", "--stage", "layout", "--repo", tmp_path])
    assert "kforge.toml" in said


@pytest.mark.parametrize(
    "argv",
    [
        ["doctor", "{nope}"],
        ["next", "{nope}"],
        ["facts", "show", "rotations", "--repo", "{nope}"],
        ["gate", "--stage", "layout", "--repo", "{nope}"],
        ["harness", "sync", "{nope}"],
    ],
)
def test_a_repo_that_is_not_there_is_an_error(tmp_path, capsys, argv):
    """`kforge doctor /nope` reported on a folder that did not exist."""
    nope = tmp_path / "nope"
    said = _refused(capsys, [a.format(nope=nope) for a in argv])
    assert str(nope) in said and "no such folder" in said


# --- help


def _commands(parser, path=()):
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs:
        yield path, parser
    for action in subs:
        for name, sub in action.choices.items():
            yield from _commands(sub, (*path, name))


def test_every_argument_of_every_command_says_what_it_is():
    silent = [
        f"{' '.join(path)}: {'/'.join(a.option_strings) or a.dest}"
        for path, parser in _commands(build_parser())
        for a in parser._actions
        if not isinstance(a, argparse._HelpAction) and not a.help
    ]
    assert silent == []


def test_every_command_says_what_it_does():
    def unnamed(parser, path=()):
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                said = {c.dest for c in action._choices_actions if c.help}
                for name, sub in action.choices.items():
                    if name not in said:
                        yield " ".join((*path, name))
                    yield from unnamed(sub, (*path, name))

    assert list(unnamed(build_parser())) == []


def test_the_top_level_help_says_what_the_exit_codes_mean(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    said = capsys.readouterr().out
    assert "Exit codes" in said
    for code in ("0", "1", "2"):
        assert f"  {code}  " in said


# --- which gates a stage runs


def test_gate_list_names_each_gate_of_the_stage_and_what_it_checks(tmp_path, capsys):
    """Nothing listed which gates a stage runs short of running it on a
    board. --list needs no board."""
    from kforge import gates

    code = main(["gate", "--stage", "layout", "--list", "--repo", str(tmp_path)])
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    ids = [g.id for g in gates.all_gates() if "layout" in g.stages]
    assert [line.split()[0] for line in lines] == ids
    assert "PCB-DRC" in ids and "FAB-ROT" not in ids
    for line in lines:
        gate_id, what = line.split(None, 1)
        assert len(what) > 20 and not what.startswith(gate_id), line


def test_every_gate_can_say_what_it_checks():
    from kforge import gates

    for gate in gates.all_gates():
        what = gates.what(gate)
        assert what and not what.endswith("."), (gate.id, what)
        assert gate.id not in what, (gate.id, what)
        assert len(what) <= 110, (gate.id, what)
        # Cut to fit the limit, FAB-FLEX's read "... one copper layer kept to".
        last = what.rsplit(" ", 1)[-1]
        assert last not in {"a", "an", "and", "of", "or", "the", "to", "with"}, (
            gate.id,
            what,
        )


# --- one spelling for where output goes


@pytest.mark.parametrize("flag", ["--out", "-o", "--output"])
def test_bom_html_takes_out_like_every_other_command(tmp_path, capsys, flag):
    board = tmp_path / "b.kicad_pcb"
    board.write_text(BOARD)
    page = tmp_path / "page.html"
    assert main(["bom", "html", str(board), flag, str(page)]) == 0
    assert page.is_file()
